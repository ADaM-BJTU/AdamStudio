"""只读的进度快照：扫描各评测的原生输出，把每次运行的状态和逐题进度汇总成一份 JSON，发布给公开的监控站点。

"运行"指 benchmarks/<评测>/output/ 下一个带标记文件（MARKERS）的目录：一次 Harbor 作业、评测中心的一个批次、原生运行器的一次输出等。
configs/benchmarks.json 登记了每个评测的 runner 类型（harbor、workbuddy、benchflow、mobile、jobbench）；输出目录是 benchmarks/<entry 或评测名>/output/（workbuddy 再加一层 subset）。
评测中心的批次（output/batches/<批次>/）是统一接口按同一形状写的，不依赖评测自己的 runner（见 studio_rows）：
  plan.json 列着题目（cases）和配置，每道题跑完写一个 case-<序号>.json，里面有状态、每次试次的得分和 token；
  没登记在 configs/benchmarks.json 里的评测，它的批次也按 plan.json 里写的评测名收进快照。

snapshot() 产出的文档，数字取自一次真实快照：

    {"schema": 1, "observed": 1797472404, "runs": [run, …]}        with_quotas 时另有 "quotas"

    run  = {"id": "e6a5d5ea81f95398", "benchmark": "terminal-bench-2.1", "label": "acp-20261213T131605Z",
            "provider": null, "protocol": null, "repetitions": null, "context": null, "outputLimit": null,
            "model": "deepseek-official/glm-5.3-flash-workbuddy", "variant": null, "version": null,
            "workers": 1, "scope": "project", "state": "finished", "start": 1797167765, "end": 1797168146,
            "updated": 1797168151, "total": 1, "done": 1, "errors": 0, "scored": 1, "active": 0,
            "taskCount": 1,
            "tasks": [{"name": "regex-log", "state": "scored", "score": 1.0, "error": null,
                       "updated": 1797168146, "step": null, "trial": "8d60479a6dbe5a11",
                       "detail": {…}, "attempt": 1}]}

发布：main() 不带 --publish 时只把快照打印到标准输出（本地预览）；带 --publish <HTTPS URL> 时，
  用 runtime/progress/publisher.pem 对序列化后的字节签名，POST 给进度 API，签名放在 X-Progress-Signature 头里。

发布边界：快照是公开的。
进入快照的只有受控的短标识（label()）、有限数值（number()）和时间戳；提示词、命令、日志、错误消息和模型输出都不读取、不发布，trace.problem() 只把它们归成固定的诊断码。
运行和试次的 id 由路径算出，路径本身不发布。
active_outputs() 读 /proc 判断运行是否还活着，但不导出命令行。
"""
import argparse
import base64
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo
from .quota import quotas
from .trace import count, harbor_detail, trial_result

# 项目根目录；main() 的 --root 默认是它，snapshot() 由此定位 configs/benchmarks.json 和 benchmarks/*/output/。
ROOT = Path(__file__).resolve().parents[1]
# 评测的原生运行器写的是不带时区的本地时间，按这个时区解释。
LOCAL_TIME = ZoneInfo("Asia/Shanghai")
# 任务的终态：有评分、出错，或者跑完了但没有评分。
# experiment() 用它数 done。
END_STATES = {"scored", "error", "done"}
# 目录里出现其中任何一个文件，就把这个目录当作一次运行（见 has_markers 和 run_folders）。
MARKERS = ("plan.json", "lock.json", "config.json", "result.json", "summary.json",
           "meta.json", "results.jsonl", "tasks.json", "run_meta.json", "selected-tasks.json", "selection.json")


def document(path, default=None):
    """读一个小 JSON 文件并返回解析结果；读不到时返回 default（没给就是 {}）。"""
    # 扫描时运行器可能正在写这个文件，读到一半的 JSON 会解析失败：当作"暂时没有"，下一次快照再读。
    # 不跟随符号链接，免得读到 output/ 之外。
    # NaN、Infinity 记成 None，因为快照用 allow_nan=False 序列化。
    try:
        if not path.is_symlink():
            return json.loads(path.read_bytes(), parse_constant=lambda _: None)
    except (OSError, ValueError):
        pass
    return {} if default is None else default


def lines(path):
    """逐行读 JSONL，产出一行一个字典；空行、坏行、不是字典的行都跳过。

    用于 results.jsonl、model-usage.jsonl 这类运行中不断追加的文件：最后一行可能还没写完。
    """
    if path.is_file():
        with path.open(encoding="utf-8", errors="replace") as source:
            for line in source:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield record


def label(value):
    """发布边界：值是一个"短标识"时原样返回，否则返回 None，调用方据此不发布它。"""
    # 快照是公开的，只有受控的短标识能进入快照。
    # 题目名、异常类名、模型 ID、运行目录名这类值由字母、数字、下划线和 @ . + : / # ( ) 空格 短横线组成，不超过 160 个字符，
      # 例：'regex-log'、'AgentTimeoutError'、'deepseek-official/glm-5.3-flash-workbuddy'。
    # 含 URL（://）、以 / 开头的路径、换行、引号或其他符号的返回 None。
    # 提示词、命令、日志和错误消息留在宿主机上，不进入快照。
    if isinstance(value, str) and re.fullmatch(r"[\w@.+:/#() -]{1,160}", value) and "://" not in value and not value.startswith("/"):
        return value
    return None


def number(value):
    """有限的数值转成 float 返回；NaN、无穷、字符串、None 都返回 None（快照用 allow_nan=False 序列化）。"""
    if isinstance(value, (float, int)) and math.isfinite(value):
        return float(value)
    return None


def moment(value):
    """ISO 8601 时间字符串转成 Unix 秒；不是字符串或解析失败时返回 None。

    不带时区的时间按 LOCAL_TIME（Asia/Shanghai）解释。
    例：moment('2026-11-24T04:30:04.024743Z') 是 1795494604.024743。
    """
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=LOCAL_TIME)
    return stamp.timestamp()


def mtime(path):
    """文件的修改时间（Unix 秒）；文件不存在或读不到时返回 0。"""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def directories(parent):
    """parent 下的子目录，按名字排序；跳过符号链接和点开头的目录。

    parent 不是目录时返回空列表。
    """
    if not parent.is_dir():
        return []
    return sorted(p for p in parent.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))


def active_outputs(root):
    """找出当前用户仍在运行的项目作业所占用的 output/ 路径，返回 Path 的集合。

    只看当前用户的进程，并且只认 runner：命令行里出现 harbor、bench、eval.sh、run.sh 等程序名，bench.py、bench.sh、baseline.cli 配合 run 子命令，
      或者是以 .worker 结尾的 Python 模块（统一接口各评测的后台 worker、评测中心的派发进程和执行进程）。
    对每个这样的进程，从命令行参数和它打开的文件描述符里收集以 <项目根>/benchmarks/ 开头、含 /output/ 的路径。
    experiment() 用它判断一个运行目录是否还有进程在写。

    读的是 /proc。
    命令行本身不导出，也不进入快照。
    """
    active = set()
    prefix = str(root / "benchmarks") + "/"
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            values = os.fsdecode((proc / "cmdline").read_bytes()).split("\0")
            names = {Path(value).name for value in values if value}
            runner = names & {"harbor", "bench", "eval.sh", "run.sh", "baseline.native_cli",
                              "baseline.mobile_runner", "baseline.skills_runner", "baseline.workbuddy_runner",
                              "jobbench_harbor.evaluate", "bench_env.run", "lcb_runner.runner.main"}
            # 命令行形如 python -m <包>.worker <运行目录>… 或 <评测> <批次>…；它们持有 output/ 下文件的句柄（launch.log、worker.log），
            # 所以下面从文件描述符里能收到路径。
            worker = any(value.endswith(".worker") for value in values)
            if not runner and not worker and not ({"bench.py", "bench.sh", "baseline.cli"} & names and "run" in values):
                continue
            for fd in (proc / "fd").iterdir():
                try:
                    values.append(os.readlink(fd))
                except OSError:
                    pass
            for value in values:
                path = value.split("=", 1)[-1] if value.startswith("--") else value
                if path.startswith(prefix) and "/output/" in path:
                    active.add(Path(path))
        except OSError:
            continue
    return active


def has_markers(path):
    """目录里存在 MARKERS 中的任何一个文件。"""
    return any((path / name).is_file() for name in MARKERS)


def run_folders(base):
    """列出 base（一个评测的 output/）之下的运行目录。
    以 terminal-bench-2.1 的 output/ 为例，三种情况都认：

    1. 目录自己带标记文件，或者带有 native/ 子目录，它就是一次运行：acp-20261213T131605Z/ 有 selected-tasks.json 和 summary.json，
         它的 Harbor 作业在 batch-01/native/ 下，由 harbor_jobs() 往下找；
    2. 名为 native 的目录：自己带标记文件时整个算一次运行；否则它的每个带标记文件的子目录各算一次；
    3. 其余目录再看一层子目录，带标记文件的子目录各算一次：batches/ 自己没有标记文件，它下面的 batch-20261214T114354-46290472/（评测中心的批次，有 plan.json）是这样找到的。

    checks、proxy-logs、cache 是辅助产物，从不当作运行，也不往下找。
    """
    for path in directories(base):
        if path.name == "native":
            if has_markers(path):
                yield path
            else:
                yield from (p for p in directories(path) if has_markers(p))
        elif path.name not in {"checks", "proxy-logs", "cache"} and (has_markers(path) or (path / "native").is_dir()):
            yield path
        elif path.name not in {"checks", "proxy-logs", "cache"}:
            # 自定义的作业常把多次按时间命名的运行放在同一个输出目录下，所以多找一层。
            yield from (p for p in directories(path) if has_markers(p))


def harbor_jobs(path, depth=0):
    """在 path 之下找出 Harbor 的作业目录，逐个产出 (作业目录, result.json 的内容, config.json 的内容)。

    判断依据：result.json 有 stats，或者 config.json 有 agents 且有 datasets 或 tasks。
    不满足时向下最多找 3 层，并跳过 agent、verifier、artifacts、exports、opencode 这些试次内部的目录。
    例：acp-20261213T131605Z 自己不是作业目录，往下两层找到 batch-01/native/（有 config.json、result.json 和各试次目录）。
    """
    report = document(path / "result.json")
    config = document(path / "config.json")
    if "stats" in report or ("agents" in config and ("datasets" in config or "tasks" in config)):
        yield path, report, config
    elif depth < 3:
        # Harbor 的作业目录和试次目录的名字里都可能有 "__"，不能靠名字区分，只能靠上面两个文件判断。
        for child in directories(path):
            if child.name not in {"agent", "verifier", "artifacts", "exports", "opencode"}:
                yield from harbor_jobs(child, depth + 1)


def reward(values):
    """从评测自己写的得分字段里取出一个数；取不到时返回 None。

    values 是字典时依次找 reward、score、success 三个键；只有一个键时取它的值（有些评测的 rewards 只有一个维度）。
    values 直接是数时也接受。
    例：reward({'reward': 1.0}) 是 1.0，reward({}) 是 None。
    """
    if isinstance(values, dict):
        for key in ("reward", "score", "success"):
            if key in values:
                return number(values[key])
        if len(values) == 1:
            return number(next(iter(values.values())))
    return number(values)


def row(name, state, score=None, error=None, updated=None, step=None):
    """一条任务记录（快照里 run.tasks 的元素）的最小形态；调用方再按需追加 trial、detail、phase、attempt。"""
    return {"name": name, "state": state, "score": score, "error": error,
            "updated": int(updated) if updated else None, "step": step}


def harbor_rows(path, report, active):
    """把一个 Harbor 作业的逐题状态整理成任务记录列表。

    题目的集合取三处的并集：作业目录下名字含 "__" 的试次目录、result.json 的 stats.evals 里的异常统计和得分统计。
    每条记录有 name（task_name 的最后一段）、state、score、error、updated，
      再追加 trial（由试次目录路径算出的 16 位编号）和 detail（见 trace.harbor_detail()）。

    状态的判定顺序：有异常是 error；有得分是 scored；有 finished_at（或 result.json 里根本没有这个字段）是 done；
    其余情况下，作业还活着是 active，不活着是 unknown。
    """
    # 异常和得分先从作业级的 stats 里取：即使某个试次自己的 result.json 因为脱敏占位符解析不了，它也还能有状态。
    errors, scores = {}, {}
    for evaluation in (report.get("stats") or {}).get("evals", {}).values():
        for kind, attempts in evaluation.get("exception_stats", {}).items():
            errors.update((key, label(kind) or "ExecutionError") for key in attempts)
        metrics = evaluation.get("reward_stats") or {}
        groups = metrics.get("reward") or metrics.get("score") or (next(iter(metrics.values())) if len(metrics) == 1 else {})
        for value, attempts in groups.items():
            try:
                score = number(float(value))
            except (TypeError, ValueError):
                continue
            scores.update((key, score) for key in attempts)
    attempts = {p.name: p for p in directories(path) if "__" in p.name}
    result = []
    for key in sorted(set(attempts) | set(errors) | set(scores)):
        # stats 里的名字必须就是一个目录名：带路径分隔符的不采用，免得拼到试次目录之外。
        if Path(key).name != key or key in {".", ".."}:
            continue
        folder = attempts.get(key, path / key)
        data = trial_result(folder / "result.json")
        name = label(str(data.get("task_name") or key.rsplit("__", 1)[0]).rsplit("/", 1)[-1])
        if not name:
            continue
        info = data.get("exception_info") or {}
        error = errors.get(key) or label(info.get("exception_type"))
        if not error and (info or (folder / "exception.txt").is_file()):
            error = "ExecutionError"
        score = scores.get(key)
        if score is None:
            score = reward((data.get("verifier_result") or {}).get("rewards", data.get("rewards")))
        finished = moment(data.get("finished_at"))
        if error:
            state = "error"
        elif score is not None:
            state = "scored"
        elif finished or (data and "finished_at" not in data):
            state = "done"
        else:
            state = "active" if active else "unknown"
        updated = finished or mtime(folder / "result.json") or mtime(folder / "config.json")
        item = row(name, state, score, error, updated)
        # 编号由试次目录的绝对路径算出：同一条路径每次得到同一个编号，而路径本身不进入快照。
        item["trial"] = uuid5(NAMESPACE_URL, str(folder)).hex[:16]
        item["detail"] = harbor_detail(folder, data, score, error, state)
        result.append(item)
    return result


def mobile_rows(run, native, active):
    """MobileGym（runner 为 mobile）的逐题状态。
    返回 (任务记录列表, 计划的题目总数或 None, 原生运行是否已结束)。

    数据来自三处：
    - native/ 以及它下面带 results.jsonl 或 summary.json 的目录：results.jsonl 每行一道题，
        有 error 或 judge_error 记为 MobileBenchmarkError，否则取 success 作得分；tasks.json 是计划要跑的题目，用来数总数；
      summary.json 里有 finished_at 或 ended_at 表示原生运行已结束；
    - run/trials/*/result.json：按试次分目录摆放的 result.json，有的运行目录会带；
    - run/model-usage.jsonl：每道题走到第几步（step），以及 token 累计，写进 detail。
      这里的 input 本来不含缓存，所以把 cached 和 cacheWrite 加回去，与 Harbor 的 n_input_tokens（含缓存）口径一致。
    """
    results, steps = {}, {}
    native_dirs = [native, *(p for p in directories(native) if (p / "results.jsonl").is_file() or (p / "summary.json").is_file())]
    totals, final_native = [], False
    for folder in native_dirs:
        selected = document(folder / "tasks.json", [])
        if isinstance(selected, list) and selected:
            totals.append(len(selected))
        summary = document(folder / "summary.json")
        final_native |= bool(summary.get("finished_at") or summary.get("ended_at"))
        for data in lines(folder / "results.jsonl"):
            name = label(data.get("task_id") or data.get("task_name"))
            if name:
                error = "MobileBenchmarkError" if data.get("error") or data.get("judge_error") else None
                score = None if error else number(data.get("success"))
                results[name] = row(name, "error" if error else "scored" if score is not None else "done", score, error)
    for file in (run / "trials").glob("*/result.json"):
        data = document(file)
        if not data:
            continue
        name = label(data.get("task_name") or file.parent.name)
        if name:
            error = label((data.get("exception_info") or {}).get("exception_type"))
            score = reward((data.get("verifier_result") or {}).get("rewards"))
            results[name] = row(name, "error" if error else "scored" if score is not None else "done", score, error, mtime(file))
    totals_by_task = defaultdict(Counter)
    for event in lines(run / "model-usage.jsonl"):
        name, step = label(event.get("task_id")), event.get("step")
        if name and isinstance(step, int):
            steps[name] = max(step, steps.get(name, 0))
            tokens = event.get("tokens") or {}
            cache = tokens.get("cache") or {}
            for field, value in (("input", tokens.get("input")), ("output", tokens.get("output")),
                                 ("reasoning", tokens.get("reasoning")), ("cached", cache.get("read")),
                                 ("cacheWrite", cache.get("write"))):
                if count(value) is not None:
                    totals_by_task[name][field] += value
    for name, step in steps.items():
        item = results.setdefault(name, row(name, "active" if active else "unknown"))
        item["step"] = step
        tok = totals_by_task[name]
        if "input" in tok:
            tok["input"] += tok.get("cached", 0) + tok.get("cacheWrite", 0)
        if tok:
            item["detail"] = {"tokens": dict(tok), "tokenSource": "opencode"}
    return list(results.values()), sum(totals) or None, final_native


def skills_rows(native, active):
    """SkillsBench（runner 为 benchflow）的逐题状态。
    返回 (任务记录列表, summary.json 的 total 或 None, 是否有 summary.json)。

    每个试次的 result.json 里有 task_name、rewards、finished_at 和几类 *_error / *_error_category 字段：
    有 error_category 就用它作错误码，否则只要任一 error 字段有值就记为 RolloutError。
    """
    results = []
    # 原生 CLI 的作业和项目的逐题运行器摆放试次的深度不同，所以三种深度都找。
    for pattern in ("*/result.json", "*/*/result.json", "*/*/*/result.json"):
        for file in native.glob(pattern):
            data = document(file)
            name = label(data.get("task_name"))
            if not name:
                continue
            has_error = data.get("error") or data.get("verifier_error") or data.get("export_error")
            error = label(data.get("error_category") or data.get("verifier_error_category")) or ("RolloutError" if has_error else None)
            score = reward(data.get("rewards"))
            state = "error" if error else "scored" if score is not None else "done"
            item = row(name, state, score, error, moment(data.get("finished_at")) or mtime(file))
            item["detail"] = harbor_detail(file.parent, data, score, error, state)
            results.append(item)
    summary = document(native / "summary.json")
    total = summary.get("total") if isinstance(summary.get("total"), int) else None
    return results, total, bool(summary)


def studio_plan(plan):
    """一份 plan.json 是不是评测中心的批次计划：里面列着 cases（每道题一项），并写明 benchmark（评测名）。"""
    return (isinstance(plan, dict) and isinstance(plan.get("cases"), list)
            and isinstance(plan.get("benchmark"), str) and bool(plan["benchmark"]))


def studio_rows(run, plan, active):
    """评测中心的批次的逐题状态。返回 (任务记录列表, 计划的试次总数或 None, 批次是否已结束)。

    批次目录里每道题一个 case-<三位序号>.json，评测中心写完一道题才写这个文件，题目的状态、每次试次的得分和 token 都在里面：
    - 有 results 时每一项是一次试次：带 error 是 error，有 reward 是 scored，否则是 done；
    - 没有 results 时看 status：error（题目准备或验收失败，原因写在 reason，只发布得出来的短标识，否则记作 CaseError）是 error，
      completed 和 cancelled 是 done，running 在批次还活着时是 active、否则是 unknown，
      其余（pending、checking、accepted、queued）和计划里有、还没有 case 文件的题目是 waiting，计划的重复次数大于 1 时每个试次各记一条。
    每条记录带 trial（由批次目录、题目的序号和试次标识算出的 16 位编号，路径本身不进入快照）
      和 detail（起止时间、counts 里的 step_finish 和 tool_use、tokens 里的 input 和 output，tokenSource 是 interface）。
    统一接口按同一形状写所有评测的批次，所以这里不需要知道评测自己的输出布局。
    例：batch-20261218T232858-967be130 的 case-000.json 是 status 为 completed、results 有一项（reward 是 1.0）时，任务记录是

        {"name": "airline-0", "state": "scored", "score": 1.0, "error": null, "updated": <结束时间>, "step": null, "trial": "<16 位编号>",
         "detail": {"start": <开始时间>, "end": <结束时间>, "counts": {"step_finish": 7, "tool_use": 5},
                    "tokens": {"input": 38288, "output": 1923}, "tokenSource": "interface"}}
    """
    config = plan.get("config") or {}
    repeats = config["repeats"] if type(config.get("repeats")) is int and config["repeats"] > 0 else 1
    planned = [entry for entry in plan["cases"] if isinstance(entry, dict)]
    files = sorted(run.glob("case-*.json"))
    results = []
    for index in range(max(len(planned), len(files))):
        entry = planned[index] if index < len(planned) else {}
        name = label(entry.get("task"))
        case = document(run / ("case-%03d.json" % index))
        if not name:
            continue
        trials = [item for item in case.get("results") or [] if isinstance(item, dict)] if isinstance(case.get("results"), list) else []
        if trials:
            for trial in trials:
                error = label(trial.get("error")) or ("TrialError" if trial.get("error") else None)
                score = reward(trial.get("reward"))
                state = "error" if error else "scored" if score is not None else "done"
                item = row(name, state, score, error, moment(trial.get("finished_at")) or moment(case.get("finished")))
                item["trial"] = uuid5(NAMESPACE_URL, "%s/%s:%s" % (run, index, trial.get("trial"))).hex[:16]
                # 评测中心的记录里 input_tokens 是含缓存的总数，各评测的统一接口都已按这个口径整理过。
                counts = {key: value for key, field in (("step_finish", "steps"), ("tool_use", "tool_calls")) if (value := count(trial.get(field))) is not None}
                tokens = {key: value for key, field in (("input", "input_tokens"), ("output", "output_tokens")) if (value := count(trial.get(field))) is not None}
                item["detail"] = {"start": moment(trial.get("started_at")), "end": moment(trial.get("finished_at")), "counts": counts,
                                  "tokens": tokens, "tokenSource": "interface" if tokens else None}
                results.append(item)
            continue
        status = case.get("status") or entry.get("status") or "pending"
        error = None
        if status == "error":
            state, error = "error", label(case.get("reason")) or "CaseError"
        elif status in {"completed", "cancelled"}:
            state = "done"
        elif status == "running":
            state = "active" if active else "unknown"
        else:
            state = "waiting"
        for _ in range(repeats if state == "waiting" else 1):
            results.append(row(name, state, None, error, moment(case.get("finished"))))
    return results, len(planned) * repeats or None, (run / "done.json").is_file()


def external_scores(run, benchmark):
    """外部评分的结果：任务 ID → 分数。
    只对 configs/benchmarks.json 里标了 generated 的评测使用。

    评分报告在 run/exports/ 下，是导出题目、提交到外部评分之后拿回来的。
    两类格式：gdpval 的报告里 tasks[] 中 status 为 graded 的项取 grade.score；LiveCodeBench 一类的报告（protocol 为 native_lcb_codegen_metrics）把 question_ids 与 graded 两个列表按位置对齐，
      取每个题目的第一个分数。
    """
    # 导出器保持提交顺序，所以 submissions.json 与 coverage.json 可以按位置一一对应，把原始题目 ID 对回任务 ID。
    exports = run / "exports"
    if not exports.is_dir():
        return {}
    coverage = document(exports / "coverage.json").get("tasks", [])
    submissions = document(exports / "submissions.json", [])
    ids = {str(s.get("question_id", s.get("task_id"))): c.get("task_id") for s, c in zip(submissions, coverage)}
    scores = {}
    for file in exports.glob("*.json"):
        if file.name in {"coverage.json", "submissions.json"}:
            continue
        report = document(file)
        if not isinstance(report, dict):
            continue
        if benchmark == "gdpval" and isinstance(report.get("graded"), int):
            for item in report.get("tasks", []):
                if item.get("status") == "graded":
                    scores[ids.get(str(item.get("task_id")))] = number((item.get("grade") or {}).get("score"))
        elif report.get("protocol") == "native_lcb_codegen_metrics":
            for qid, grades in zip(report.get("question_ids", []), report.get("graded", [])):
                if grades:
                    scores[ids.get(str(qid))] = number(grades[0])
    return scores


def experiment(root, name, spec, run, active_paths):
    """把一个运行目录汇总成快照里的一条 run 记录（字段见模块说明里的 run）。

    root 是项目根，name 是评测名，spec 是 configs/benchmarks.json 里它的条目（用到 runner 和 generated 两个字段），run 是运行目录，
      active_paths 是 active_outputs() 的结果。

    逐题记录按 spec["runner"] 取：评测中心的批次（plan.json 是 studio_plan() 认的形状）用 studio_rows()，不看 runner；
      否则 mobile 用 mobile_rows()，benchflow 用 skills_rows()，
      其余三种（harbor、workbuddy、jobbench）都按 Harbor 作业处理，用 harbor_jobs() 找作业、harbor_rows() 整理逐题状态。
    评测标了 generated 时，得分改用 external_scores() 的外部评分。
    选题文件里有、但还没有逐题记录的题目补成 waiting。

    scope 区分两类运行："project" 带 plan.json 或选题文件（评测中心或项目的批次脚本提交，选题文件列出要跑的题目），"native" 是直接用评测自己的运行器跑的。

    state 的取值：
    - running：作业还活着，并且还没做完；
    - partial / errors / finished：所有作业都已结束（或已有 execution-summary.json），或者 done 已到 total。
      没做完是 partial，有错误是 errors，否则是 finished；generated 的评测跑完但还有题没评分时是 grading；
    - unconfirmed：没有活着的进程，也判断不出已经结束。
    """
    plan = document(run / "plan.json")
    selected = [item for item in (plan.get("selected_task_ids") or []) if label(item)]
    phases = [p for p in directories(run) if re.fullmatch(r"(?:phase|batch-)\d+", p.name) and (p / "plan.json").is_file()]
    if phases and not plan:
        plans = [document(p / "plan.json") for p in phases]
        plan = plans[0]
        selected = list(dict.fromkeys(t for child in plans for t in child.get("selected_task_ids", []) if label(t)))
    # 外层选题文件里还有尚未创建批次的题目，也并入 selected，它们在逐题记录里以 waiting 出现。
    for filename in ("selected-tasks.json", "selection.json"):
        manifest = document(run / filename, [])
        if isinstance(manifest, list) and manifest:
            keys = [(e.get("task_id") or e.get("id") or e.get("name")) if isinstance(e, dict) else e for e in manifest]
            selected = list(dict.fromkeys([*selected, *(k for k in keys if label(k))]))
            break
    model = plan.get("model") or {}
    if studio_plan(plan):
        # 评测中心的批次把模型、重复次数和并发写在 config 和顶层，没有 model 这一项：按同样的键名补一份，下面的公共逻辑照常用。
        config = plan.get("config") or {}
        model = {"model_id": config.get("model"), "attempts": config.get("repeats"), "workers": plan.get("concurrency")}
    native = run / "native" if (run / "native").is_dir() else run
    active = any(path.is_relative_to(run) for path in active_paths)
    model_name = label(model.get("model_id"))
    version = label(model.get("opencode_version"))
    variant = label(model.get("variant") or model.get("reasoning_effort"))
    context = count(model.get("context_tokens"))
    output_limit = count(model.get("max_output_tokens"))
    workers = model.get("workers")
    start = mtime(run / "plan.json") or mtime(run / "config.json") or mtime(run)
    end = None
    totals, finished_jobs, starts, updates, ends = [], [], [], [start], []
    done_native = errors_native = active_native = 0
    provider_hosts = set()
    rows = []
    kind = spec["runner"]
    if studio_plan(plan):
        rows, total, complete = studio_rows(run, plan, active)
        if total:
            totals.append(total)
        finished_jobs.append(complete)
        # 批次结束时派发者写 done.json，里面的 finished 就是整个批次的结束时间。
        ended = moment(document(run / "done.json").get("finished"))
        if ended:
            updates.append(ended)
            ends.append(ended)
    elif kind == "mobile":
        rows, total, complete = mobile_rows(run, native, active)
        if total:
            totals.append(total)
        finished_jobs.append(complete)
    elif kind == "benchflow":
        rows, total, complete = skills_rows(native, active)
        if total:
            totals.append(total)
        finished_jobs.append(complete)
    else:
        for folder, report, config in harbor_jobs(native):
            stats = report.get("stats") or {}
            started, updated, ended = (moment(report.get(key)) for key in ("started_at", "updated_at", "finished_at"))
            if started:
                starts.append(started)
            if updated or ended:
                updates.append(ended or updated)
            if ended:
                ends.append(ended)
            finished_jobs.append(ended is not None)
            total = report.get("n_total_trials")
            if not isinstance(total, int):
                trials = document(folder / "lock.json").get("trials")
                total = len(trials) if isinstance(trials, list) else None
            if isinstance(total, int):
                totals.append(total)
            done_native += stats.get("n_completed_trials", stats.get("n_trials", 0)) or 0
            errors_native += stats.get("n_errored_trials", stats.get("n_errors", 0)) or 0
            active_native += stats.get("n_running_trials", 0) or 0
            workers = workers or config.get("n_concurrent_trials")
            agent = next(iter(config.get("agents") or []), {})
            provider_hosts.update(h for h in agent.get("extra_allowed_hosts") or [] if isinstance(h, str))
            # WorkBuddy 的 config 把代理角色（solver、judge、grader 这类占位名）写在 model_name 里，它不是模型标识。
            native_model = label(agent.get("model_name"))
            if not model_name and native_model not in {"solver", "judge", "grader"}:
                model_name = native_model
            kwargs = agent.get("kwargs") or {}
            version = version or label(kwargs.get("version") or kwargs.get("OPENCODE_VERSION"))
            variant = variant or label(kwargs.get("OPENCODE_VARIANT"))
            context = context or count(kwargs.get("context_window"))
            output_limit = output_limit or count((kwargs.get("model_params") or {}).get("max_output_tokens"))
            batch = harbor_rows(folder, report, active)
            phase = next((p.name for p in phases if folder.is_relative_to(p)), None)
            if phase:
                for task in batch:
                    task["phase"] = phase
            rows.extend(batch)
    if starts:
        start = min(starts)
    if finished_jobs and all(finished_jobs) and ends:
        end = max(ends)
    if spec.get("generated"):
        grades = external_scores(run, name)
        for item in rows:
            item["score"] = grades.get(item["name"])
            if item["state"] in {"scored", "done"}:
                item["state"] = "scored" if item["score"] is not None else "done"
    # 同一个试次可能既有评分又有执行错误，所以完成数和错误数各算各的，互不排斥；都取原生统计与逐题记录里较大的一个。
    done = max(done_native, sum(item["state"] in END_STATES for item in rows))
    errors = max(errors_native, sum(item["state"] == "error" for item in rows))
    scored = sum(item["score"] is not None for item in rows)
    repetitions = model.get("attempts") or 1
    total = max(sum(totals), len(selected) * repetitions, done) if totals or selected else None
    present = Counter(item["name"] for item in rows)
    for task in selected:
        for _ in range(max(0, repetitions - present[task])):
            rows.append(row(task, "waiting"))
    last_update = max([*updates, mtime(run / "model-usage.jsonl"), mtime(run / "execution-summary.json"),
                       *(item["updated"] or 0 for item in rows)])
    terminal = bool(finished_jobs and all(finished_jobs)) or (run / "execution-summary.json").is_file()
    if active and (total is None or done < total):
        state = "running"
        end = None
    elif terminal or (total and done >= total):
        state = "partial" if total and done < total else "errors" if errors else "finished"
        if spec.get("generated") and state == "finished" and scored < done:
            state = "grading"
    else:
        state = "unconfirmed"
    if state == "running":
        # 作业刚开始时可能还没有任何试次目录，只能报告运行中的数量；所以活跃数取原生统计与逐题记录里较大的一个。
        active_count = max(active_native, sum(item["state"] == "active" for item in rows))
    else:
        active_count = 0
    sequence = defaultdict(int)
    for item in rows:
        sequence[item["name"]] += 1
        item["attempt"] = sequence[item["name"]]
    rid = uuid5(NAMESPACE_URL, run.relative_to(root).as_posix()).hex[:16]
    # 同一个模型 ID 可能由两家服务商提供：先按计划里选定的凭据变量名判断服务商，判断不了再看作业放行过的主机名。
    key_slot = model.get("api_key_env")
    provider = {"GLM_5_3_FLASH_API_KEY": "zhipu", "ARK_API_KEY": "volcengine"}.get(key_slot)
    hosts = {"open.bigmodel.cn": "zhipu", "ark.cn-beijing.volces.com": "volcengine"}
    matched = {hosts[h] for h in provider_hosts if h in hosts}
    if not provider and len(matched) == 1:
        provider = matched.pop()
    return {"id": rid, "benchmark": name, "label": label(run.name), "provider": provider,
            "protocol": label(plan.get("score_protocol")), "repetitions": count(repetitions) if plan else None,
            "context": context, "outputLimit": output_limit, "model": model_name, "variant": variant,
            "version": version, "workers": workers if isinstance(workers, int) else None,
            "scope": "project" if plan or selected else "native", "state": state, "start": int(start), "end": int(end) if end else None,
            "updated": int(last_update), "total": total, "done": done, "errors": errors, "scored": scored,
            "active": active_count, "taskCount": len(set(selected)) if selected else None, "tasks": rows}


def snapshot(root, proxy=None, *, with_quotas=False):
    """扫描全部评测，返回一份快照：{"schema": 1, "observed": <Unix 秒>, "runs": [run, …]}。
    只读，不写文件。

    评测清单取自 <root>/configs/benchmarks.json，读不到时抛 ValueError。
    每个评测的输出目录是 benchmarks/<entry 或评测名>/output/，runner 为 workbuddy 时再加 subset 一层。
    没登记的评测，再看 benchmarks/<评测名>/output/batches/ 下评测中心的批次：评测名取 plan.json 里写的，不要求有 runner。
    runs 的排序是运行中的在前、其余按开始时间从新到旧。
    with_quotas 为 True 时再加一个 "quotas" 键，值是 quota.quotas() 的结果。
    """
    specs = document(root / "configs/benchmarks.json")
    if not specs:
        raise ValueError("Benchmark registry is unavailable")
    alive = active_outputs(root)
    runs, seen = [], set()
    for name, spec in specs.items():
        output = root / "benchmarks" / spec.get("entry", name) / "output"
        if spec["runner"] == "workbuddy":
            output /= spec["subset"]
        for run in run_folders(output):
            seen.add(run)
            runs.append(experiment(root, name, spec, run, alive))
    for benchmark in directories(root / "benchmarks"):
        for run in run_folders(benchmark / "output" / "batches"):
            if run in seen or not studio_plan(plan := document(run / "plan.json")):
                continue
            runs.append(experiment(root, label(plan["benchmark"]) or benchmark.name, {"runner": "interface"}, run, alive))
    runs.sort(key=lambda run: (run["state"] == "running", run["start"]), reverse=True)
    # 快照里的事件总数有上限（event_budget）。
    # 排在前面的运行（运行中的、最近的）先分到完整的 recent 事件；
    # 轮到后面的运行时预算不够了，就只留第一个事件和最近的若干个。
    # 各类事件的计数（counts）始终是完整的。
    event_budget = 24000
    for run in runs:
        for task in run["tasks"]:
            detail = task.get("detail") or {}
            events = detail.get("events") or []
            keep = min(len(events), max(2, event_budget))
            if keep < len(events):
                detail["events"] = [events[0], *events[-(keep - 1):]]
            event_budget = max(0, event_budget - keep)
    result = {"schema": 1, "observed": int(datetime.now(timezone.utc).timestamp()), "runs": runs}
    if with_quotas:
        result["quotas"] = quotas(root, proxy)
    return result


def main():
    """命令行入口。

    不带 --publish 时把快照打印到标准输出（本地预览，--quotas 可附上配额）；带 --publish <HTTPS URL> 时发布：先对序列化后的字节签名，再 POST 给进度 API，
      站点回复的 JSON 里 saved 不为真时视为未保存，抛 RuntimeError。
    --proxy 指定访问 HTTPS 时走的代理。
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--publish", help="HTTPS URL of the progress API")
    parser.add_argument("--proxy", help="Project network exit for HTTPS")
    parser.add_argument("--quotas", action="store_true", help="Include provider account meters in a local preview")
    args = parser.parse_args()
    root = args.root.resolve()
    payload = json.dumps(snapshot(root, args.proxy, with_quotas=bool(args.publish or args.quotas)),
                         ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if not args.publish:
        print(payload.decode())
        return
    # 对将要发送的这串字节本身签名：先序列化再签名，签名与内容一一对应。
    # 私钥在项目的私有运行目录 runtime/progress/ 下，不进 Git。
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(root / "runtime/progress/publisher.pem")],
                               input=payload, capture_output=True, check=True).stdout
    req = Request(args.publish, data=payload, method="POST", headers={
        "Content-Type": "application/json", "X-Progress-Signature": base64.b64encode(signature).decode(),
        "User-Agent": "OpenCode-Progress/1",
    })
    opener = build_opener(ProxyHandler({"https": args.proxy} if args.proxy else {}))
    # 项目代理在部署期间可能短暂重置 TLS 连接：用同一份已签名的快照重试，最多请求 3 次，失败后分别等 1 秒、2 秒再试。
    # 只对限流（429）、网关错误（502、503、504）和连接层的 OSError 重试，其他错误直接抛出。
    for attempt in range(3):
        try:
            with opener.open(req, timeout=15) as reply:
                if not json.load(reply).get("saved"):
                    raise RuntimeError("The website did not confirm the progress snapshot")
            return
        except HTTPError as error:
            if error.code not in {429, 502, 503, 504} or attempt == 2:
                raise
        except OSError:
            if attempt == 2:
                raise
        time.sleep(2 ** attempt)


if __name__ == "__main__":
    main()
