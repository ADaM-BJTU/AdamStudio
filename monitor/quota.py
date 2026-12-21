"""采样两个 Coding Plan 套餐的用量配额，不运行任何模型。

"Coding Plan"是模型服务商的订阅套餐：智谱 BigModel（GLM）和火山方舟（Volcengine Ark）各一个，按 5 小时、周、月三个窗口给额度。
本模块只向服务商的用量接口发查询请求，返回两张"卡片"，每张形如：

    {"provider": "zhipu", "checked": <Unix 秒>, "observed": <Unix 秒或 null>, "state": "ok", "periods": [
        {"window": "5h", "unit": "allowance", "percent": …, "used": …, "limit": …,
         "remaining": …, "reset": …}, …]}

    provider   "zhipu" 或 "volcengine"
    checked    这次采样的时间；observed 是最后一次成功读到数字的时间
    state      ok（取到配额）、no_plan（账号没有套餐）、denied（凭据无效或无权限）、needs_key（没有凭据）、
               unavailable（从来没取到过）、stale（以前取到过、这次失败，沿用上次的数字）
    periods    每个窗口一项。智谱按 unit 分成 allowance（token 额度）、credits、calls；方舟只有 allowance，
               而且只给 percent 和 reset，used、limit、remaining 是 None

上游是 monitor/progress.py 的 snapshot(with_quotas=True)，结果放在快照的 "quotas" 键里随快照发布。
唯一的写入是缓存 runtime/progress/quotas.json（这个目录不存在时不写）。
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


# 智谱的用量接口：GET，Authorization 头里放智谱的密钥。
ZHIPU = "https://open.bigmodel.cn/api/monitor/usage/quota/limit"
# 方舟的用量接口：按 Volcengine V4 签名协议签名的 POST，请求在 ark_request() 里构造。
ARK_HOST = "open.volcengineapi.com"
ARK_QUERY = "Action=GetCodingPlanUsage&Version=2024-01-01"
# 要读的三个环境变量的名字（不是值）：智谱一把密钥，方舟一对访问密钥。
KEYS = {"GLM_5_3_FLASH_API_KEY", "VOLCENGINE_ACCESS_KEY", "VOLCENGINE_SECRET_KEY"}


class NoRedirect(HTTPRedirectHandler):
    """拒绝重定向的 URL 打开器插件：请求带着凭据，跟随 3xx 可能把 Authorization 头或签名发给别的主机。

    redirect_request 返回 None 时，urllib 遇到重定向会抛 HTTPError，由 quotas() 当作暂时取不到处理。
    """
    def redirect_request(self, *args):
        """一律返回 None，即不构造跟随重定向的请求；urllib 因此抛 HTTPError，由 quotas() 处理。"""
        return None


def val(v):
    """把服务商返回的数值整理成非负数：整数给 int，否则给 float。
    负数、NaN、无穷或转换不了的值返回 None。

    能被 float() 接受的都行，所以数字字符串也算：val('12.5') 是 12.5。
    """
    try:
        n = float(v)
        if math.isfinite(n) and n >= 0:
            return int(n) if n.is_integer() else n
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def reset_time(v):
    """把窗口的重置时间统一成 Unix 秒：毫秒时间戳（不小于 10**11）除以 1000，秒时间戳原样返回。

    例：reset_time(1797472404000) 和 reset_time(1797472404) 都是 1797472404。
    不大于 10**9 的值不是时间戳，返回 None。
    """
    n = val(v)
    if n and n > 10**9:
        return int(n / 1000 if n >= 10**11 else n)
    return None


def normalize_zhipu(data):
    """把智谱用量接口的响应整理成 periods 列表。

    data.limits 里每一项是一个限制：type 是 CREDIT_LIMIT、TOKENS_LIMIT、TIME_LIMIT 之一，
      分别对应 unit 为 credits、allowance、calls；(unit, number) 是窗口，(3, 5) 对应 "5h"，(6, 1) 对应 "week"，(5, 1) 对应 "month"。
    只收 type 和窗口都认得的项，percent、used、limit、remaining 直接取响应里的数值。

    响应表示失败时（success 为 false，或 code 不是 200、0）抛 PermissionError，由 quotas() 记成 denied。
    limits 非空却一项都认不出时抛 ValueError("unknown window")：这不能当成"没有套餐"。
    """
    if data.get("success") is False or str(data.get("code")) not in {"200", "0", "None"}:
        raise PermissionError
    periods = []
    for item in data["data"]["limits"]:
        unit = {"CREDIT_LIMIT": "credits", "TOKENS_LIMIT": "allowance", "TIME_LIMIT": "calls"}.get(item.get("type"))
        window = {(3, 5): "5h", (6, 1): "week", (5, 1): "month"}.get((item.get("unit"), item.get("number")))
        if unit and window:
            periods.append({"window": window, "unit": unit, "percent": val(item.get("percentage")),
                            "used": val(item.get("currentValue")), "limit": val(item.get("usage")),
                            "remaining": val(item.get("remaining")), "reset": reset_time(item.get("nextResetTime"))})
    if data["data"]["limits"] and not periods:
        raise ValueError("unknown window")
    return periods


def ark_request(ak, sk, now):
    """构造查询方舟用量的 POST 请求，按 Volcengine V4 签名协议签名。
    只签 GetCodingPlanUsage 这一个只读动作。

    ak、sk 是方舟的一对访问密钥，now 是用来生成签名时间的 UTC 时刻。
    """
    body = b"{}"
    digest = hashlib.sha256(body).hexdigest()
    date = now.strftime("%Y%m%dT%H%M%SZ")
    headers = {"Content-Type": "application/json", "Host": ARK_HOST, "X-Content-Sha256": digest, "X-Date": date}
    ordered = sorted((k.lower(), v) for k, v in headers.items())
    signed = ";".join(k for k, _ in ordered)
    canonical = "\n".join(["POST", "/", ARK_QUERY, "".join(f"{k}:{v}\n" for k, v in ordered), signed, digest])
    scope = f"{date[:8]}/cn-beijing/ark/request"
    to_sign = "\n".join(["HMAC-SHA256", date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    signing = sk.encode()
    for part in scope.split("/"):
        signing = hmac.digest(signing, part.encode(), "sha256")
    signature = hmac.new(signing, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = f"HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed}, Signature={signature}"
    return Request(f"https://{ARK_HOST}/?{ARK_QUERY}", data=body, headers=headers, method="POST")


def normalize_ark(data):
    """把方舟用量接口的响应整理成 periods 列表。

    Result.QuotaUsage 里每一项的 Level 是 session、weekly、monthly 之一，对应 "5h"、"week"、"month" 窗口。
    方舟只给 Percent 和 ResetTimestamp，所以每项的 unit 固定是 allowance，used、limit、remaining 是 None。

    响应带 Error 时抛 PermissionError（记成 denied）；QuotaUsage 非空却一项都认不出时抛 ValueError("unknown window")。
    """
    if (data.get("ResponseMetadata") or {}).get("Error"):
        raise PermissionError
    items = data["Result"]["QuotaUsage"]
    windows = {"session": "5h", "weekly": "week", "monthly": "month"}
    result = [{"window": windows[item["Level"]], "unit": "allowance", "percent": val(item.get("Percent")),
               "used": None, "limit": None, "remaining": None, "reset": reset_time(item.get("ResetTimestamp"))}
              for item in items if item.get("Level") in windows]
    if items and not result:
        raise ValueError("unknown window")
    return result


def credentials(root):
    """返回 {环境变量名: 值}，只含 KEYS 里的三个变量。

    运行器和监控共用项目根目录的 .env：先取进程环境里已有的，再从 .env 里补上还没有的，进程环境优先。
    逐行扫描 .env 时只收这三个变量的值，其他行不看。
    """
    values = {k: os.environ[k] for k in KEYS if os.environ.get(k)}
    path = root / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, _, v = line.partition("=")
            if key.strip() in KEYS and v.strip():
                values.setdefault(key.strip(), v.strip().strip("\"'"))
    return values


def quotas(root, proxy=None):
    """采样两个服务商的配额，返回两张卡片的列表（先 zhipu，后 volcengine），两个请求并发发出。

    缓存在 runtime/progress/quotas.json。
    某个服务商 5 分钟内（300 秒）采样过、且上次的结果不是 needs_key，就直接用缓存，不再发请求。
    结果与缓存不同时才重写缓存（先写临时文件，再 os.replace）。

    单个服务商的采样过程：
    1. 没有凭据：返回 needs_key；
    2. 发请求（8 秒超时；给了 proxy 就走代理）。
       HTTP 400、401、403 或 PermissionError 记成 denied；
    3. 其他失败（网络错误、5xx、响应认不出）不向外抛：上次有过数字就返回 stale，并沿用上次的 periods 和 observed；否则返回 unavailable。

    checked 是"这次采样"的时间，observed 是"最后一次成功读到"的时间，两者不同就说明数字是旧的。
    """
    now = int(time.time())
    cache = root / "runtime/progress/quotas.json"
    try:
        previous = {q["provider"]: q for q in json.loads(cache.read_text())}
    except (OSError, ValueError, KeyError, TypeError):
        previous = {}
    keys = credentials(root)
    def read(provider):
        """采样一个服务商并返回它的卡片；各步骤与状态的含义见外层 quotas() 的说明。"""
        old = previous.get(provider, {})
        ready = bool(keys.get("GLM_5_3_FLASH_API_KEY")) if provider == "zhipu" else bool(
            keys.get("VOLCENGINE_ACCESS_KEY") and keys.get("VOLCENGINE_SECRET_KEY"))
        if ready and old.get("state") != "needs_key" and 0 <= now - old.get("checked", 0) < 300:
            return old
        card = {"provider": provider, "checked": now, "observed": None, "state": "needs_key", "periods": []}
        if not ready:
            return card
        try:
            if provider == "zhipu":
                req = Request(ZHIPU, headers={"Authorization": keys["GLM_5_3_FLASH_API_KEY"]})
            else:
                req = ark_request(keys["VOLCENGINE_ACCESS_KEY"], keys["VOLCENGINE_SECRET_KEY"], datetime.now(timezone.utc))
            opener = build_opener(ProxyHandler({"https": proxy} if proxy else {}), NoRedirect())
            with opener.open(req, timeout=8) as response:
                data = json.loads(response.read(1024 * 1024))
            periods = normalize_zhipu(data) if provider == "zhipu" else normalize_ark(data)
            return {**card, "state": "ok" if periods else "no_plan", "periods": periods, "observed": now}
        except HTTPError as e:
            if e.code in {400, 401, 403}:
                return {**card, "state": "denied"}
        except PermissionError:
            return {**card, "state": "denied"}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        # 暂时取不到时沿用上一次成功读到的数字和它的时间 observed，让读者知道这是旧数据。
        return {**card, "state": "stale" if old.get("periods") else "unavailable",
                "periods": old.get("periods", []), "observed": old.get("observed")}

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(read, ("zhipu", "volcengine")))
    if cache.parent.is_dir() and result != list(previous.values()):
        with tempfile.NamedTemporaryFile("w", dir=cache.parent, delete=False) as f:
            json.dump(result, f)
        os.replace(f.name, cache)
    return result
