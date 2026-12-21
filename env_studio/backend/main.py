"""Env Studio 的服务入口：组装应用、访问控制和异常映射。
业务在各界面包里。

处在依赖方向的最右端：被 ASGI 服务器加载（uvicorn env_studio.backend.main:app，见 env_studio/run.sh），
  导入 assistant、evaluation、workspace 三个界面包的路由器，自己不实现任何业务。
它只做五件事：

1. 装配：FastAPI 应用、gzip 压缩（500 字节以上的响应才压）、路由器，以及构建后的前端静态资源（工作台之外的 /connect 路径也返回这份入口页面）；
2. 模型服务的生命周期：启动时拉起 Studio 托管的 OpenCode 服务（opencode/process.py），退出时结束它；
   同时启动评测通知的后台循环（assistant/watch.py），退出时取消；
3. 访问控制：按请求的 Host 和连接来源区分"本机直连"与"经公网域名访问"，后者要求密码登录（见 local_requests）；
4. 请求格式的底线：除 GET、HEAD、OPTIONS 外只接受 application/json（见 local_requests）；
5. 异常到状态码的映射：各层只抛领域错误（platform/errors.py）或 ValueError，这里统一变成 {"detail": ...}。

adam 助手的对话不经过这里自己的路由：前端经 opencode/proxy.py 转发的 /opencode/api/* 直接使用 OpenCode 服务。

访问配置在导入时读一次：env_studio/.access.env（每行 KEY=VALUE，
  # 开头是注释）里的 STUDIO_ALLOWED_HOSTS、STUDIO_ACCESS_PASSWORD、STUDIO_SESSION_SECRET，同名环境变量优先。
没有配置密码时，公网入口一律 403。
"""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import hmac
import os
import re
import secrets
import sys
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from env_interface import InterfaceError

from .assistant import cards, panel, watch
from .evaluation import center
from .opencode import connect, process, proxy, settings, tools
from .platform.errors import StudioError
from .workspace import drafts, packages, sources, stars, updates


@asynccontextmanager
async def lifespan(_: FastAPI):
    """启动时先起内部工具接口，再拉起 Studio 托管的 OpenCode 服务；退出时结束它。

    内部工具接口（opencode/tools.py）是插件里 adam_* 工具的回调入口，服务的环境变量里要写下它的地址和凭据，所以它先启动。
    服务启动失败（例如缺少模型凭据）不让 Studio 起不来：原因写到标准错误，之后助手面板的第一次请求会再试一次（opencode/proxy.py 的 forward）。
    """
    token = secrets.token_urlsafe(32)
    interface = tools.serve(token)
    process.SERVER.tools = (interface.server_address[1], token)
    try:
        await asyncio.to_thread(process.SERVER.ensure)
    except StudioError as exc:
        print(f'OpenCode 服务未启动：{exc}', file=sys.stderr, flush=True)
    # 评测通知的后台循环：盯着已经启动的批次，到点往助手的对话里发通知（assistant/watch.py）。
    watcher = asyncio.create_task(watch.poll())
    try:
        yield
    finally:
        watcher.cancel()
        await proxy.disconnect()
        process.SERVER.stop()


app = FastAPI(title="Env Studio", lifespan=lifespan)
# 各个路由器在这里挂载；前端的静态资源在文件末尾挂载，必须在它们之后。
app.add_middleware(GZipMiddleware, minimum_size=500)
app.include_router(proxy.router)
app.include_router(settings.router)
app.include_router(connect.router)
app.include_router(watch.router)
app.include_router(cards.router)
app.include_router(panel.router)
app.include_router(center.router)
app.include_router(sources.router)
app.include_router(packages.router)
app.include_router(stars.router)
app.include_router(drafts.router)
app.include_router(updates.router)

# 会话 cookie 的名字与有效期（14 天，单位秒）。
_SESSION_COOKIE = "studio_session"
_SESSION_TTL = 14 * 86400
# 登录限速：同一客户端在 _LOGIN_WINDOW 秒内密码错误达到 _LOGIN_MAX_ATTEMPTS 次就暂时拒绝。
_LOGIN_WINDOW = 300
_LOGIN_MAX_ATTEMPTS = 10
# 失败的时间戳只记在服务进程的内存里，按客户端分组；服务重启后清零。
_FAILED_LOGINS: dict[str, list[float]] = defaultdict(list)


def _load_access_config() -> tuple[set[str], str, str]:
    """读出 (允许的公网主机名集合, 访问密码, 会话签名密钥)。

    .access.env 是服务器上的私有文件（不进 Git），同名环境变量优先于文件。
    主机名按逗号分隔并统一成小写；会话密钥没有单独配置时用访问密码代替。
    三者都读不到时返回空集合和空串，表示"没有配置公网访问"。
    """
    values: dict[str, str] = {}
    config_file = Path(__file__).resolve().parents[1] / ".access.env"
    if config_file.is_file():
        for raw_line in config_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            values[key.strip()] = val.strip()
    for key in ("STUDIO_ALLOWED_HOSTS", "STUDIO_ACCESS_PASSWORD", "STUDIO_SESSION_SECRET"):
        if os.environ.get(key) is not None:
            values[key] = os.environ[key]
    hosts = {h.strip().lower() for h in values.get("STUDIO_ALLOWED_HOSTS", "").split(",") if h.strip()}
    password = values.get("STUDIO_ACCESS_PASSWORD", "")
    secret = values.get("STUDIO_SESSION_SECRET", "") or password
    return hosts, password, secret


# 导入时读一次：改了 .access.env 或环境变量，要重启服务才生效。
ALLOWED_HOSTS, ACCESS_PASSWORD, SESSION_SECRET = _load_access_config()


def _make_session_token(secret: str, expires_at: int) -> str:
    """会话令牌 "<过期时间戳>.<HMAC-SHA256(密钥, 过期时间戳)>"。

    令牌里只有过期时间，签名证明它是服务器签发的；验证不需要服务器保存任何会话状态。
    """
    sig = hmac.new(secret.encode("utf-8"), str(expires_at).encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{expires_at}.{sig}"


def _verify_session_token(token: str, secret: str) -> bool:
    """令牌格式正确、没有过期、签名一致时返回 True；任何一项不满足都返回 False，不区分原因。

    exp_str.isdigit() 先挡住不是数字的时间戳；签名用 hmac.compare_digest 比较，不按字节提前返回。
    """
    if not token or not secret or "." not in token:
        return False
    exp_str, _, sig = token.partition(".")
    if not exp_str.isdigit():
        return False
    expires_at = int(exp_str)
    if expires_at <= int(time.time()):
        return False
    expected = hmac.new(secret.encode("utf-8"), exp_str.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _safe_next_path(raw: str | None) -> str:
    """登录后跳回去的位置：只接受以单个 "/" 开头的站内路径。

    以 "//" 开头的地址会被浏览器当成协议相对地址（//example.com 相当于 https://example.com），所以它和其它不合规的取值一样退回首页 "/"。
    """
    if raw and raw.startswith("/") and not raw.startswith("//"):
        return raw
    return "/"


# 登录页：只有一个密码框的表单，提交到 POST /_auth/login。
# 页面脚本对 next 参数的校验与 _safe_next_path 是同一规则。
_LOGIN_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Env Studio 登录</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0; min-height: 100vh; display: grid; place-items: center;
      background: #0b0f17; color: #e5e7eb;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }
    .card {
      width: min(92vw, 380px); padding: 28px; border-radius: 16px;
      background: #131a26; border: 1px solid #243044;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
    }
    h1 { margin: 0 0 8px; font-size: 20px; font-weight: 600; }
    p { margin: 0 0 20px; font-size: 13px; color: #94a3b8; }
    input {
      width: 100%; padding: 11px 14px; border-radius: 10px; font-size: 15px;
      border: 1px solid #334155; background: #0b1220; color: #f8fafc; outline: none;
    }
    input:focus { border-color: #3b82f6; }
    button {
      width: 100%; margin-top: 14px; padding: 11px; border: 0; border-radius: 10px;
      background: #2563eb; color: #fff; font-size: 15px; font-weight: 600; cursor: pointer;
    }
    button:disabled { opacity: 0.6; cursor: wait; }
    .err { margin-top: 12px; min-height: 18px; font-size: 13px; color: #f87171; }
  </style>
</head>
<body>
  <form class="card" id="login-form">
    <h1>Env Studio</h1>
    <p>请输入访问密码以继续</p>
    <input id="pw" type="password" autocomplete="current-password" placeholder="访问密码" required autofocus />
    <button id="btn" type="submit">登录</button>
    <div class="err" id="err"></div>
  </form>
  <script>
    const params = new URLSearchParams(location.search);
    const nextRaw = params.get("next") || "/";
    const nextUrl = (nextRaw.startsWith("/") && !nextRaw.startsWith("//")) ? nextRaw : "/";
    const form = document.getElementById("login-form");
    const pw = document.getElementById("pw");
    const btn = document.getElementById("btn");
    const err = document.getElementById("err");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      err.textContent = "";
      btn.disabled = true;
      try {
        const res = await fetch("/_auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ password: pw.value }),
        });
        if (res.ok) {
          location.replace(nextUrl);
          return;
        }
        const data = await res.json().catch(() => ({}));
        err.textContent = data.detail || "登录失败";
      } catch {
        err.textContent = "网络错误，请重试";
      } finally {
        btn.disabled = false;
      }
    });
  </script>
</body>
</html>"""


class LoginPayload(BaseModel):
    """登录请求体：只有 password 一个字段。"""
    password: str


@app.get("/_auth/login", include_in_schema=False)
def auth_login_page(request: Request):
    """GET /_auth/login：登录页。

    配置了密码且会话令牌还有效时，直接跳回 next 指定的页面。
    """
    if ACCESS_PASSWORD and _verify_session_token(request.cookies.get(_SESSION_COOKIE, ""), SESSION_SECRET):
        return RedirectResponse(url=_safe_next_path(request.query_params.get("next")), status_code=302)
    return HTMLResponse(_LOGIN_HTML)


@app.post("/_auth/login", include_in_schema=False)
def auth_login_submit(body: LoginPayload, request: Request):
    """POST /_auth/login：校验密码，成功后下发 14 天有效的会话 cookie。

    同一客户端在 _LOGIN_WINDOW 秒内密码错误达到 _LOGIN_MAX_ATTEMPTS 次就返回 429，登录成功后清零。"
    同一客户端"优先取 cf-connecting-ip（请求经 CDN 回源时由它给出真实来源），没有这个头就用连接地址。
    没有配置访问密码时返回 403。
    比较密码用 compare_digest；cookie 设 httponly 和 samesite=lax，经 https 访问时（x-forwarded-proto 为 https，
      或连接本身是 https）再加 secure。
    """
    if not ACCESS_PASSWORD:
        return JSONResponse({"detail": "未配置公网访问密码"}, status_code=403)
    client_key = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "unknown")
    now = time.time()
    attempts = [ts for ts in _FAILED_LOGINS[client_key] if now - ts < _LOGIN_WINDOW]
    _FAILED_LOGINS[client_key] = attempts
    if len(attempts) >= _LOGIN_MAX_ATTEMPTS:
        return JSONResponse({"detail": "尝试次数过多，请 5 分钟后再试"}, status_code=429)
    if not hmac.compare_digest(body.password, ACCESS_PASSWORD):
        attempts.append(now)
        return JSONResponse({"detail": "密码错误"}, status_code=401)
    _FAILED_LOGINS.pop(client_key, None)
    expires_at = int(now) + _SESSION_TTL
    token = _make_session_token(SESSION_SECRET, expires_at)
    is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    response = JSONResponse({"ok": True})
    response.set_cookie(
        key=_SESSION_COOKIE,
        value=token,
        max_age=_SESSION_TTL,
        httponly=True,
        secure=is_https,
        samesite="lax",
        path="/",
    )
    return response


@app.post("/_auth/logout", include_in_schema=False)
def auth_logout():
    """POST /_auth/logout：让浏览器删掉会话 cookie。

    令牌是无状态的签名（见 _make_session_token），服务器上没有可吊销的记录；logout 只是让浏览器不再带着它。
    """
    response = JSONResponse({"ok": True})
    response.delete_cookie(key=_SESSION_COOKIE, path="/")
    return response


@app.middleware("http")
async def local_requests(request: Request, call_next):
    """每个请求都要过的两道关：谁能访问，以及写请求的格式。

    第一道按 Host 头（已转成小写）分三种情况。
    服务只监听回环地址（见 env_studio/run.sh），带着公网 Host 的请求只能是经同机上的代理转发进来的：
    1. Host 是 localhost、本机的回环地址或 [::1]（可带端口）：本机直连，免密。
       连接来源也必须是回环地址，否则 403—— 从别的机器带着本机的 Host 头进来的请求，不能被当成"本机"。
    2. Host 在 STUDIO_ALLOWED_HOSTS 里：公网入口。
       必须配置了访问密码，没配就 403，宁可拒绝也不留无密码的入口。
       除 /_auth/login、/_auth/logout 外都要有效的会话 cookie；没有时，/api/ 下的请求和不是 GET、HEAD 的请求回 401（detail 是"请先登录"），
         页面请求回 302 到 /_auth/login?next=<原路径和查询串>，登录后跳回去。
    3. 其它 Host：403，一律不处理。

    第二道：GET、HEAD、OPTIONS 之外的方法，Content-Type 必须是 application/json（忽略 ;charset=... 这类参数），否则 415。
    本服务不提供 CORS：别的网页用 fetch 发 JSON 要先通过预检，表单又发不出这个类型，所以会改动数据的接口不会被跨站提交。

    最后给前端资源补缓存头，只在响应是 200 时设置，不覆盖下游已经设置的取值：/assets/ 下是文件名带内容哈希的构建产物，/glass/ 下是固定的图片资源，
      都可以缓存一年（immutable）；入口 / 与 /index.html，以及同样返回入口页面的 /connect，每次都要向服务器重新确认（no-cache）。
    """
    # 同时检查连接来源和 Host；本机直连免密，经由白名单公网域名访问时强制登录校验。
    host = request.headers.get("host", "").lower()
    # 反向代理转发进来的请求，连接地址也是回环地址。
    is_local_client = bool(request.client and request.client.host in {"127.0.0.1", "::1", "localhost"})
    is_local_host = bool(re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", host))
    hostname = host if host.startswith("[") else host.split(":", 1)[0]
    is_remote_host = not is_local_host and hostname in ALLOWED_HOSTS
    if is_local_host:
        if not is_local_client:
            return JSONResponse({"detail": "仅允许本机访问"}, status_code=403)
    elif is_remote_host:
        if not ACCESS_PASSWORD:
            return JSONResponse({"detail": "未配置公网访问密码"}, status_code=403)
        if request.url.path not in {"/_auth/login", "/_auth/logout"}:
            if not _verify_session_token(request.cookies.get(_SESSION_COOKIE, ""), SESSION_SECRET):
                # 接口请求不重定向（JSON 调用方和事件流连接都没法跟着跳到登录页），回 401；只有页面请求才 302 到登录页。
                if request.url.path.startswith(("/api/", "/opencode/api/")) or request.method not in {"GET", "HEAD"}:
                    return JSONResponse({"detail": "请先登录"}, status_code=401)
                target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
                return RedirectResponse(url=f"/_auth/login?next={quote(target, safe='/')}", status_code=302)
    else:
        return JSONResponse({"detail": "仅允许本机访问"}, status_code=403)
    request.state.local = is_local_host and is_local_client
    # 第二道关：写请求只接受 JSON。
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/json":
            return JSONResponse({"detail": "请求必须使用 application/json"}, status_code=415)
    # 两道关都过了，交给路由。
    response = await call_next(request)
    if request.method in {"GET", "HEAD"} and response.status_code == 200:
        path = request.url.path
        if path.startswith("/assets/") or path.startswith("/glass/"):
            response.headers.setdefault("Cache-Control", "private, max-age=31536000, immutable")
        elif path in {"/", "/index.html", "/connect"}:
            response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    """请求体或查询参数不合请求模型时返回 422，只报第一处错误。

    例：{"detail": "repeats: Input should be less than or equal to 3"}，或
    {"detail": "overrides.output_tokens: Input should be a valid integer"}。FastAPI 默认返回整份错误列表（带输入值和
    上下文），这里只留字段路径和消息：用户看懂错在哪就够了，请求体也不回显。
    """
    error = exc.errors()[0]
    field = ".".join(map(str, error["loc"]))
    return JSONResponse({"detail": f"{field}: {error['msg']}"}, status_code=422)


@app.exception_handler(ValueError)
@app.exception_handler(InterfaceError)
@app.exception_handler(FileExistsError)
@app.exception_handler(FileNotFoundError)
async def interface_error(request: Request, exc: Exception):
    """没有登记状态码的失败在这里变成响应。
    四类各对应一种情况：

    - ValueError → 400：参数或状态不合法，消息就是给用户看的原因。
      各层的普通函数靠抛它表达"请求不成立"，例如 center.build_plan 的"<框架展示名>的重复次数最多为 1"、catalog.catalog 的"此评测尚未接入运行接口"。
    - InterfaceError → 400：统一环境接口调用失败（能力未实现、后端命令失败、未注册的评测）。
    - FileExistsError → 409：要创建的分支名已经存在。
    - FileNotFoundError → 404，消息固定：原始消息里带磁盘路径，不返回给浏览器。

    StudioError 及其子类不走到这里，它们由下面按各自 status 的处理器返回。
    """
    # 异常的消息就是给用户看的原因；空消息换成一句固定的说明。
    detail = str(exc).strip() or "环境接口调用失败"
    if isinstance(exc, InterfaceError) and "\n" in detail:
        # 适配器的子进程意外崩溃时给出完整堆栈，回复里只带末行。
        detail = detail.splitlines()[-1]
    if isinstance(exc, FileExistsError):
        status = 409
    elif isinstance(exc, FileNotFoundError):
        status, detail = 404, "未找到任务资源或对照分支"
    else:
        status = 400
    return JSONResponse({"detail": detail}, status_code=status)


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    """没有预料到的异常：500，响应里只有固定的一句话。

    堆栈不进 JSON：框架在发出响应后重新抛出这个异常，由 ASGI 服务器打印到服务的标准错误。
    """
    return JSONResponse({"detail": "环境服务内部错误"}, status_code=500)


@app.exception_handler(StudioError)
async def studio_error(request: Request, exc: StudioError):
    """业务层和基础层的领域异常按其状态码返回。

    例：evaluation.center.batch 对不存在的批次抛 NotFound，响应就是 404 {"detail": "批次不存在，请刷新列表"}。
    """
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


# 构建后的前端 <项目根>/env_studio/frontend/dist。
# 必须挂在所有路由之后：挂在 "/" 的静态资源会接管所有没有被 API 路由匹配的路径。
# html=True 让访问目录路径（包括 / 本身）时返回该目录下的 index.html。
# 没有构建产物时只有 API。
DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
if DIST.is_dir():
    # /connect 是工作台之外的一个独立路径（给助手连接模型服务的页面，前端 features/Connect.tsx）：
    # 这里把入口页面还给浏览器，前端按地址栏里的路径决定画工作台还是画这一页。要写在静态资源之前，否则会被它接管。
    @app.get("/connect", include_in_schema=False)
    def connect_page():
        """GET /connect：还给浏览器前端的入口页面，不缓存（和 / 一样每次向服务器重新确认）。"""
        return FileResponse(DIST / "index.html", media_type="text/html", headers={"Cache-Control": "no-cache"})

    app.mount("/", StaticFiles(directory=DIST, html=True), name="frontend")
