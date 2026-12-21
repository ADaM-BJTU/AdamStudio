"""读试次目录里的结构化执行记录，产出可以公开的进度细节：阶段时间线、事件与工具计数、token 汇总、pytest 结果和诊断码。

上游是 monitor/progress.py：harbor_rows、skills_rows 用 harbor_detail()，harbor_rows 还用 trial_result()。
读者是公开的监控站点，所以这里有一条硬边界：发布的是"关于记录的统计"，不是记录本身。

"试次"（trial）指评测自己的执行框架跑一道题的那一次，目录里有 result.json、agent/、verifier/ 等。

读了什么、发布什么：
- result.json：trial_result() 把它整份解析出来（Harbor 会把部分数值写成不带引号的 [REDACTED]，先换成 null），
    调用方只从中取 task_name、时间戳、rewards、exception_type 和 agent_result 里的 token 数；
- agent/opencode.txt（OpenCode 的逐行事件流）：trace() 只取事件类型、时间戳、工具名、重试次数和 step_finish 里的 token 数。
  工具的输入参数、模型输出、推理文本不读取；工具名不在已知列表里的一律记作 'other'；
- exception.txt、verifier/test-stdout.txt：file_tail() 只读末尾 64 KiB，problem() 在其中匹配固定的故障特征，返回一个诊断码。
  文件内容本身不进入返回值，公开站点只收到这个码。

harbor_detail() 的一份真实返回值（terminal-bench-2.1 的试次 install-windows-3.11__Te6hAvg）：

    {"start": 1795494604, "end": 1795495043,
     "stages": [{"kind": "environment", "state": "finished", "start": 1795494604, "end": 1795494606,
                 "code": null}, …],
     "counts": {}, "tools": {}, "events": [], "tokens": {"input": 24154, "cached": 412864, "output": 4464},
     "tokenSource": "harbor", "tests": {"passed": 4}, "artifacts": ["verifier", "reward", "manifest"]}
"""
from collections import Counter, deque
from datetime import datetime
import json
import re


def trial_result(path):
    """读取试次的 result.json 并返回字典；文件不存在、是符号链接或解析不了时返回 {}。"""
    # Harbor 会把 result.json 里的部分数值写成不带引号的 [REDACTED]（例："output": [REDACTED]），这不是合法 JSON。
    # 只把这个占位符换成 null 再解析，为的是读到原生的时间戳和用量；其余内容原样保留。
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
        try:
            return json.loads(raw)
        except ValueError:
            return json.loads(re.sub(r"(:\s*)\[REDACTED\](?=\s*[,}])", r"\1null", raw))
    except (OSError, ValueError):
        return {}


def count(v):
    """非负的整数原样返回，其他一律返回 None。

    用 type(v) is int 而不是 isinstance，是为了把 bool 排除在外（bool 是 int 的子类）。
    NaN、浮点、负数也不要。
    """
    return v if type(v) is int and v >= 0 else None


def stamp(v):
    """把时间统一成 Unix 秒；无法识别时返回 None。

    数值按毫秒（不小于 10**11）或秒解释：stamp(1795494604000) 和 stamp(1795494604) 都是 1795494604。
    字符串按 ISO 8601 解析，末尾的 Z 换成 +00:00：stamp('2026-11-24T04:30:04.024743Z') 是 1795494604。
    """
    if isinstance(v, (int, float)) and 0 < v < 10**15:
        return int(v / 1000 if v >= 10**11 else v)
    if isinstance(v, str):
        try:
            return int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp())
        except (ValueError, OverflowError):
            pass
    return None


def file_tail(path):
    """读文件末尾最多 64 KiB，转成小写返回；不是普通文件或是符号链接时返回空串，读不了也返回空串。

    只读末尾，是因为调用方要的是最后的结果（pytest 的汇总行、异常的结尾），而整份日志可能很长。
    转小写是为了让 problem() 的匹配不区分大小写。
    """
    if path.is_symlink() or not path.is_file():
        return ""
    try:
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - 65536))
            return f.read().decode(errors="replace").lower()
    except OSError:
        return ""


def problem(text):
    """把一段日志文本归成一个固定的诊断码；认不出来返回 None。
    text 应当是 file_tail() 得到的小写文本。

    特征按优先级从上到下匹配，先命中先得：
    - pytest_missing：pytest 没装或不在 PATH 里；
    - registry_eof：出现 docker.io 或 manifest，同时出现 eof 或 failed to do request（拉镜像时 registry 连接中断）；
    - image_short_read：出现 short read，或者同时出现 unexpected end of file 和 layer（镜像层没下载完整）；
    - connection_reset：econnreset 或 connection reset by peer；
    - rate_limit：出现 429，并且出现 rate、quota、too many、limit 之一（只有 429 不算：它也可能只是日志里某个数字的一部分）；
    - timeout：timed out 或 timeout；
    - proxy_error：proxyerror。

    返回值只能是上面这几个常量之一。
    公开站点收到的是诊断码，不是命令、日志或服务商消息的原文。
    真实的 exception.txt 里最常见的是智能体超时留下的 'timed out'，归为 timeout。
    """
    if "no module named pytest" in text or "pytest: command not found" in text:
        return "pytest_missing"
    if ("docker.io" in text or "manifest" in text) and ("eof" in text or "failed to do request" in text):
        return "registry_eof"
    if "short read" in text or "unexpected end of file" in text and "layer" in text:
        return "image_short_read"
    if "econnreset" in text or "connection reset by peer" in text:
        return "connection_reset"
    if "429" in text and any(word in text for word in ("rate", "quota", "too many", "limit")):
        return "rate_limit"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "proxyerror" in text:
        return "proxy_error"
    return None


def trace(path):
    """读 OpenCode 的事件流 agent/opencode.txt（每行一个 JSON 事件），返回 (counts, tools, totals, events, reason)。

    - counts：各类事件的次数，键是 step_start、step_finish、tool_use、text、reasoning、retry、error；
    - tools：各工具的调用次数；工具名不在 known_tools 里的记作 'other'；
    - totals：step_finish 事件里 token 的累计，键是 input、output、reasoning、cached、cacheWrite；
    - events：时间线，每项是 {"kind", "at", "tool", "code", "attempt"}。
      只保留第一个事件和最近的 299 个；
    - reason：retry 或 error 事件给出的最后一个诊断码（problem() 的返回值），没有则是 None。

    counts、tools、totals 统计的是全部事件，不受时间线截断的影响。
    文件不存在或是符号链接时各项为空。
    只读事件的结构字段，不读 part 里的文本内容。
    """
    counts, tools, totals = Counter(), Counter(), Counter()
    first, recent = [], deque(maxlen=299)
    reason = None
    # 时间线只留第一个事件和最近的一段（deque 上限 299）；计数器统计全部事件。
    kinds = {"step_start", "step_finish", "tool_use", "text", "reasoning", "retry", "error"}
    known_tools = {"bash", "shell", "read", "write", "edit", "glob", "grep", "apply_patch", "webfetch",
                   "task", "todowrite", "list", "lsp", "skill", "question"}
    if path.is_file() and not path.is_symlink():
        with path.open(encoding="utf-8", errors="replace") as source:
            for line in source:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") not in kinds:
                    continue
                kind = event["type"]
                part = event.get("part") or {}
                tool = None
                code = None
                if kind == "tool_use":
                    # 工具名只认 known_tools 这一组，别的（包括自定义工具）一律记作 'other'，不让任意字符串进入快照。
                    tool = part.get("tool") if part.get("tool") in known_tools else "other"
                    tools[tool] += 1
                if kind in {"retry", "error"}:
                    code = problem(str(event.get("error", "")).lower())
                    reason = code or reason
                if kind == "step_finish":
                    tokens = part.get("tokens") or {}
                    cache = tokens.get("cache") or {}
                    for k, value in (("input", tokens.get("input")), ("output", tokens.get("output")),
                                     ("reasoning", tokens.get("reasoning")), ("cached", cache.get("read")),
                                     ("cacheWrite", cache.get("write"))):
                        if count(value) is not None:
                            totals[k] += value
                counts[kind] += 1
                item = {"kind": kind, "at": stamp(event.get("timestamp")), "tool": tool,
                        "code": code, "attempt": count(event.get("attempt"))}
                if not first:
                    first.append(item)
                else:
                    recent.append(item)
    return counts, tools, totals, first + list(recent), reason


def harbor_detail(folder, data, score, error, state):
    """一个试次的进度细节，即快照里任务记录的 detail。

    folder 是试次目录，data 是 trial_result() 的结果，score、error、state 是调用方已经判定的得分、错误码和状态。
    返回的字段：

    - start、end：试次的开始与结束时间（Unix 秒）；
    - stages：environment、setup、agent、verifier 四个阶段，
        各带 state（unobserved / observed / active / finished / error）、start、end 和 code（出错时的诊断码）。
      出错时判定是哪个阶段失败的：镜像拉取的问题算 environment，智能体的事件流里有错误、或异常类型里含 agent 算 agent，否则取最后一个已开始的阶段；
    - counts、tools、events：trace() 的结果；
    - tokens、tokenSource：token 汇总。
      优先用 Harbor 写在 agent_result 里的 n_input_tokens、n_cache_tokens、n_output_tokens（tokenSource 为 'harbor'）；没有时用事件流里 step_finish 的累计（tokenSource 为 'opencode'）。
      两种来源的 input 含义不同：Harbor 的 input 已含缓存读写，事件流的 input 不含，所以用事件流时把 cached 和 cacheWrite 加回 input，
        让发布的 input 始终是含缓存的总数；
    - tests：pytest 汇总行的结果，例：'4 passed in 12.10s' 解析成 {"passed": 4}；
    - artifacts：试次目录里存在哪些产物文件，是 agent、verifier、reward、exception、manifest 的子集。

    模块说明里有一份真实的返回值。
    """
    counts, tools, step_tokens, events, agent_problem = trace(folder / "agent/opencode.txt")
    exception = file_tail(folder / "exception.txt")
    failure = problem(exception)
    test_log = file_tail(folder / "verifier/test-stdout.txt")
    verify_problem = problem(test_log)
    tests = {}
    # pytest 的汇总行可能同时报多种结果（如 3 passed, 1 failed），setup 阶段就失败时也可能没有汇总行。
    # 从末尾往前找，取第一条汇总行。
    for line in reversed(test_log.splitlines()):
        outcomes = re.findall(r"\b(\d+) (passed|failed|skipped|errors?|xfailed|xpassed)\b", line)
        if outcomes and (" in " in line or "===" in line):
            tests = {k.rstrip("s") if k in {"errors", "error"} else k: int(n) for n, k in outcomes}
            break
    # 有完整的 pytest 汇总行，说明 verifier 确实跑完了：即使测试名里有 timeout 这样的词，也不把 verifier 记为出错。
    # 没有汇总行时，只保留 pytest 缺失和代理错误两种诊断，其余的词不作数。
    if tests or verify_problem not in {"pytest_missing", "proxy_error"}:
        verify_problem = None
    stages = []
    timing = (("environment", "environment_setup"), ("setup", "agent_setup"),
              ("agent", "agent_execution"), ("verifier", "verifier"))
    failed_stage = None
    if error or failure:
        if failure in {"registry_eof", "image_short_read"}:
            failed_stage = "environment"
        elif agent_problem or "agent" in str(error).lower() or "agent" in str((data.get("exception_info") or {}).get("exception_type","")).lower():
            failed_stage = "agent"
        else:
            failed_stage = next((name for name, key in reversed(timing)
                                 if (data.get(key) or {}).get("started_at")), None)
    for name, key in timing:
        segment = data.get(key) or {}
        start, end = stamp(segment.get("started_at")), stamp(segment.get("finished_at"))
        status = "unobserved"
        code = None
        if name == failed_stage:
            status, code = "error", (agent_problem or failure) if name == "agent" else failure
        elif end or (name == "verifier" and score is not None):
            status = "finished"
        elif start or (name == "agent" and counts):
            status = "active" if state == "active" else "observed"
        if name == "verifier" and verify_problem:
            status, code = "error", verify_problem
        stages.append({"kind": name, "state": status, "start": start, "end": end, "code": code})
    # Harbor 的 input 已含缓存读写；事件流里的 output 和 reasoning 是分开报的，哪里有就用哪里的。
    native = data.get("agent_result") or {}
    tokens = {key: val for key, field in (("input", "n_input_tokens"), ("cached", "n_cache_tokens"),
                                          ("output", "n_output_tokens")) if (val := count(native.get(field))) is not None}
    source = "harbor" if tokens else "opencode"
    if not tokens and step_tokens:
        tokens.update(step_tokens)
        if "input" in tokens:
            tokens["input"] += tokens.get("cached", 0) + tokens.get("cacheWrite", 0)
    if "reasoning" in step_tokens:
        tokens["reasoning"] = step_tokens["reasoning"]
    if "cacheWrite" in step_tokens:
        tokens["cacheWrite"] = step_tokens["cacheWrite"]
    artifacts = [key for key, f in (("agent", "agent/opencode.txt"), ("verifier", "verifier/test-stdout.txt"),
                                    ("reward", "verifier/reward.txt"), ("exception", "exception.txt"),
                                    ("manifest", "artifacts/manifest.json")) if (folder / f).is_file()]
    return {"start": stamp(data.get("started_at")), "end": stamp(data.get("finished_at")),
            "stages": stages, "counts": dict(counts), "tools": dict(tools), "events": events,
            "tokens": tokens, "tokenSource": source if tokens else None, "tests": tests, "artifacts": artifacts}
