"""读取 Harbor 为这个评测写出的试次：验收作业里的每个试次，以及一次运行里模型解题与官方复评的一对试次。

Harbor 给每个试次建一个目录，目录名是 <任务目录名的前 32 个字符>__<7 位随机后缀>。
验收的输出在 output/runs/acceptance-<编号>/<分支号>/ 下，一次运行在 output/runs/<run_id>/ 下，两者都是 Harbor 的作业目录：

    oracle/<试次名>/                 验收：参考解跑 k 次，每次一个试次
    negatives/<试次名>/              验收：什么都不做（nop）一次，每份补丁回放一次
    generate/<试次名>/               运行：模型解题，agent/trajectory.json 是轨迹，agent/model.patch 是交出的补丁
    native/<试次名>/                 运行：官方 verifier 在全新容器里复评 model.patch

每个试次目录里有：
    config.json                 这个试次用的智能体：名字（oracle、nop）或导入路径与参数（补丁回放的 source_job）
    result.json                 评分与异常：verifier_result.rewards.reward、exception_info、agent_result 里的 token 用量
    agent/replay.json           仅补丁回放：回放的是哪份补丁、有没有应用成功（apply_rc 为 0 才是应用上了）
    verifier/output.json        官方 parser.py 的逐项结果：tests[].name 与 tests[].status

对外只有三个函数：acceptance_rows() 给验收用，run_rows() 给一次运行的记录用，record_metrics() 为试次写效率指标。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
from typing import Any

#: 一次试次目录里可以列给界面下载的文件（相对试次目录的路径）。
TRIAL_FILES = ("agent/model.patch", "agent/trajectory.json", "result.json", "verifier/output.json",
               "verifier/run-script-stdout.txt", "verifier/run-script-stderr.txt")


def read_native(path: Path) -> Any:
    """读取 Harbor 写出的 JSON：数值位置上的 [REDACTED] 换成 null，NaN 与 Infinity 记为 None。

    Harbor 导出结果时把敏感字符串替换成 [REDACTED]，它出现在本应是数字的位置时文件不是合法 JSON。
    正则只替换处在值位置的标记（前面是冒号、逗号或左括号，后面是逗号、右花括号或右方括号），字符串值里的 [REDACTED] 原样保留。
    """
    source = re.sub(r"([:\[,]\s*)\[REDACTED\](?=\s*[,}\]])", r"\1null", path.read_text(encoding="utf-8"))
    return json.loads(source, parse_constant=lambda _: None)


def agent_label(trial: Path, default: str) -> str:
    """一个试次用的智能体叫什么：补丁回放记它 source_job 目录的名字，其余记智能体的名字。

    source_job 目录由验收按补丁的名字建（见 service.py 的 _replay_agent），所以它的目录名就是补丁的标签，例：sources/round-1/instance_…__source。
    智能体既没有 source_job 也没有名字时用 default：验收的作业里 oracle 作业只跑 oracle，negatives 作业里不是回放的就是 nop。
    """
    path = trial / "config.json"
    config = read_native(path) if path.is_file() else {}
    agent = config.get("agent") or {}
    source_job = (agent.get("kwargs") or {}).get("source_job")
    if source_job:
        return Path(source_job).name
    return agent.get("name") or str(agent.get("import_path") or "").partition(":")[0] or default


def trial_row(trial: Path, label: str) -> dict[str, Any]:
    """把一个试次目录读成一行：reward、error、逐项测试、补丁回放的记录和起止时间。

    例：验收里回放 round-1 补丁的一个试次是
        {'trial': 'qutebrowser-c09e143-contract__KxPFCiT', 'agent': 'round-1', 'reward': 0.0, 'error': None,
         'tests': {'tests/unit/misc/test_guiprocess.py::test_cleanup': 'PASSED', …},
         'replay': {'task': 'qutebrowser-c09e143-contract', 'patch': '…/agent/model.patch', 'apply_rc': 0, …}}
    verifier/output.json 不存在（verifier 没跑起来）时 tests 是空字典；reward 取不到时是 None。
    """
    result = read_native(trial / "result.json")
    info = result.get("exception_info") or {}
    output = trial / "verifier" / "output.json"
    tests = {item.get("name"): item.get("status") for item in read_native(output).get("tests", [])} if output.is_file() else {}
    replay = trial / "agent" / "replay.json"
    return {
        "trial": trial.name,
        "agent": label,
        "reward": ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward"),
        "error": info.get("exception_type"),
        "error_message": info.get("exception_message"),
        "tests": tests,
        "replay": read_native(replay) if replay.is_file() else None,
        "agent_result": result.get("agent_result") or {},
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
    }


def scored_reward(trial_dir: Path) -> tuple[Any, str | None]:
    """一个解题试次在官方复评里的 (reward, 异常类型)，找不到对应的复评试次时是 (None, None)。

    这个评测把一次尝试写成两个试次：解题试次（generate/ 下，有轨迹和补丁）与复评试次（native/ 下，有评分），两边的目录名后缀各自随机，对应不上。
    复评试次的 agent/replay.json 记着它回放的补丁路径，路径里带解题试次的目录名，靠它把两边连起来。
    例：解题试次 generate/instance_flipt-io__flipt-e2bd19d__ZNx3ipX 的补丁是 …/ZNx3ipX/agent/model.patch，
      native/instance_flipt-io__flipt-e2bd19d__eYwFRmN/agent/replay.json 的 patch 指向它，于是返回 (1.0, None)。
    """
    for replay_path in sorted((trial_dir.parents[1] / "native").glob("*/agent/replay.json")):
        replay = read_native(replay_path)
        patch_path = str(replay.get("patch") or "").rstrip("/")
        if patch_path.endswith(f"/{trial_dir.name}/agent/model.patch") or patch_path.endswith(f"/instance_{trial_dir.name}/agent/model.patch"):
            result = read_native(replay_path.parents[1] / "result.json")
            info = result.get("exception_info") or {}
            return ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward"), info.get("exception_type")
    return None, None


def acceptance_rows(job_dir: Path, default: str) -> list[dict[str, Any]]:
    """一个验收作业目录下的全部试次，每个试次一行，见 trial_row；job_dir 是 acceptance-<编号>/<分支号>/<作业名>。"""
    return [trial_row(path.parent, agent_label(path.parent, default)) for path in sorted(job_dir.glob("*/result.json"))]


def required_tests(config: dict[str, Any]) -> list[str]:
    """官方 test.sh 要求必须通过的测试：fail_to_pass 与 pass_to_pass 的并集，去重后按名字排序。

    config.json 里这两项有两种写法：JSON 列表，或列表的字符串形式。
    例：qutebrowser 的 config.json 里是列表；protonmail 的 config.json 里是 "['… | useLink skips failing fetch if already attempted before', …]" 这样的字符串，
      官方 test.sh 先按 JSON 解析、失败再按 Python 字面量解析，这里用同样的顺序。
    """
    names: set[str] = set()
    for key in ("fail_to_pass", "pass_to_pass"):
        value = config.get(key, [])
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                value = ast.literal_eval(value)
        names.update(value or [])
    return sorted(names)


def failed_required(tests: dict[str, Any], required: list[str]) -> list[str]:
    """必过测试里没通过的那些：状态不是 PASSED 的，以及逐项结果里根本没出现的。

    没出现也算没过，这是官方 test.sh 的口径：Go 的测试只在通过时打印 --- PASS 行，失败的测试在输出里是缺失的。
    例：flipt 的回放试次里 tests 没有前 4 项新测试，required 里一共 14 项，返回的就是这 4 项的名字。
    """
    return sorted(name for name in required if tests.get(name) != "PASSED")


def _counts(tests: dict[str, Any]) -> dict[str, int]:
    """逐项结果的三个计数：passed、failed（不是 PASSED 的）和 total。"""
    passed = sum(status == "PASSED" for status in tests.values())
    return {"passed": passed, "failed": len(tests) - passed, "total": len(tests)}


def run_rows(directory: Path) -> list[dict[str, Any]]:
    """一次运行的公开试次：generate/ 下的解题试次和 native/ 下的复评试次按目录名排序后一一配对。

    directory 是 output/runs/<run_id>/。
    这个评测的作业模板每道题只跑一次（n_attempts 为 1），所以两边各有一个试次；多出来、配不上对的试次不列。
    每一行是 core.runs.PUBLIC_FIELDS 里的字段加 tests，另带两项不公开的位置（trial_path 是解题试次目录，result_path 是复评试次目录）。
    评分取复评试次的 reward；步数、工具调用数和 token 用量取解题试次；error 是两边异常里先出现的一个。

    例：一次运行的唯一试次是
        {'trial': 'qutebrowser-c09e143-dehint__AbCdEfG', 'reward': 1.0, 'error': None, 'steps': 12, 'tool_calls': 27,
         'input_tokens': 53581, 'output_tokens': 106035, 'started_at': '…', 'finished_at': '…', 'receipts': [],
         'tests': {'passed': 105, 'failed': 0, 'total': 105}, 'cache_tokens': 1617152, 'trial_path': '…', 'result_path': '…'}

    补丁在复评容器里没应用上时 error 记 PatchApplyError：这时评的是没打补丁的代码，0 分不能算模型这道题的失分，要让调用方看见。
    """
    rows = []
    solving = sorted(path.parent for path in directory.glob("generate/*/result.json"))
    grading = sorted(path.parent for path in directory.glob("native/*/result.json"))
    for generate, native in zip(solving, grading):
        agent = trial_row(generate, "solver")
        grade = trial_row(native, "replay")
        trajectory = generate / "agent" / "trajectory.json"
        steps = read_native(trajectory).get("steps") or [] if trajectory.is_file() else []
        usage = agent["agent_result"]
        patch = generate / "agent" / "model.patch"
        replay = grade["replay"] or {}
        error = agent["error"] or grade["error"]
        if replay.get("apply_rc") != 0 and patch.is_file() and patch.stat().st_size:
            error = error or "PatchApplyError"
        rows.append({
            "trial": generate.name,
            "reward": grade["reward"],
            "error": error,
            "steps": len(steps),
            "tool_calls": sum(len(step.get("tool_calls") or []) for step in steps),
            "input_tokens": usage.get("n_input_tokens"),
            "cache_tokens": usage.get("n_cache_tokens"),
            "output_tokens": usage.get("n_output_tokens"),
            "started_at": agent["started_at"],
            "finished_at": agent["finished_at"],
            "receipts": [],
            "tests": _counts(grade["tests"]),
            "trial_path": str(generate),
            "result_path": str(native),
        })
    return rows


def record_metrics(directory: Path) -> list[str]:
    """为一次运行的每个解题试次写出效率指标（<试次目录>/metrics.json），返回写出了的试次目录名。

    协议、采集器和计价在 tools/metrics.py：record_trial() 按试次目录里的文件认执行框架，例如 agent/dsh-home 下有会话日志就是 deepseek-harness。
    某个试次写不出来（例：这种执行框架还没有采集器）只打印一行原因（随 launch.log 保留），不影响评分。
    """
    from tools.metrics import record_trial

    written = []
    for path in sorted(directory.glob("generate/*/result.json")):
        try:
            record_trial(path.parent)
        except Exception as exc:
            print(f"效率指标未写出（{path.parent.name}）：{type(exc).__name__}: {exc}", flush=True)
        else:
            written.append(path.parent.name)
    return written


def trajectory_path(run_root: Path, trial: str) -> Path:
    """一次运行里某个解题试次的轨迹文件；试次不存在、越出 generate/ 或超过 64 MiB 时抛 ValueError。

    例：run_root 是 output/runs/<run_id>，trial 是 qutebrowser-c09e143-dehint__AbCdEfG，返回 <run_root>/generate/<trial>/agent/trajectory.json。
    """
    from tools.records import identifier

    root = (run_root / "generate").resolve()
    path = root / identifier(trial) / "agent" / "trajectory.json"
    if not path.resolve().is_relative_to(root) or not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("轨迹不存在或超过在线查看上限")
    return path


def artifact_names(run_root: Path, trial: str) -> list[str]:
    """一次运行里某个解题试次已有的产物文件名（按 TRIAL_FILES 里列过的那些），不含子目录以外的文件。

    run_root 须是解析过的绝对路径，试次目录不在其中时返回空列表。
    例：一次完成的运行返回 ['model.patch', 'output.json', 'result.json', 'run-script-stderr.txt', 'run-script-stdout.txt', 'trajectory.json']。
    """
    from tools.records import identifier

    root = run_root / "generate" / identifier(trial)
    if run_root.resolve() != run_root or not root.is_dir():
        return []
    return sorted(Path(name).name for name in TRIAL_FILES if (root / name).is_file())
