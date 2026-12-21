"""从 WorkBuddy 原生 Harbor 试次目录读取一次运行的评分、实际使用的模型配置和脱敏后的实践反馈，并把分支试次与原题基线对照。

试次（trial）是 Harbor 跑一道题的那一次，目录名是 <题目 ID 前 32 个字符>__<随机后缀>。
一次运行的目录里，Harbor 的输出在 native/<日期>__<时间>/ 下。
以封存在 output/env_interface/ 的一次 web 运行为例：

    output/env_interface/run-20261215T145957-c68b35ec/
    ├── run.json                        运行记录；worker 把本模块算出的 profile、comparison 并进去
    └── native/2026-12-15__23-00-03/
        ├── result.json                 整个作业的汇总
        └── sdk-status-compatibility-matrix__jKXGFwL/   一个试次
            ├── result.json             评分在 verifier_result.rewards：reward、tests_passed、tests_total
            ├── agent/trajectory.json   轨迹；顶层 agent 段记着实际使用的框架和模型
            └── verifier/
                ├── practice_feedback.json        实践反馈（原生链路写入时已经脱敏）
                ├── evidence/eval-report.json    web 分集的评分报告：dimensions.*.items[].id / status
                └── results.xml                  office、code 分集的 JUnit 报告（web 试次没有这个文件）

本模块只读不写。
上游是 worker.py（试次跑完后调用 trial_profile、compare_trials）；下游是原生包 workbuddy_bench 的 parse_junit_checks，
  以及原生启动器留下的实例清单 scripts/logs/instances/<instance_id>/manifest.json。
两个约定：result.json 的 config 段里，verifier.env 带着评审模型的凭据，所以只挑固定的几个键读，不把整段抄进记录；
轨迹里的步骤（提示词、工具输出、推理）一律不读，只用顶层 agent 段的框架名和型号。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tools.records import read_json
from .service import BENCH_DIR


def _judge_settings(trial: Path, config: dict, live_judge: dict | None) -> dict:
    """解析评审模型（LLM judge）实际使用的型号和输出上限，返回 {"model": ..., "max_output_tokens": ...} 里有的键。

    result.json 的 verifier.env 里，WORKBUDDY_VERIFIER_LLM_MODEL 只是一个占位符 "judge"，真正的型号要在三个地方找，后面的覆盖前面的：
    1. 启动计划：trial 往上三级是作业目录（日期目录、native、作业目录），里面有 plan.json 时取它 judge 段；
    2. live_judge：调用方直接给的 judge 配置，只取非空值；
    3. 实例清单：config.task.path 指向 .workspace/tmp/staged/<instance_id>/...，
         原生启动器把解析好的评审配置留在 scripts/logs/instances/<instance_id>/manifest.json 的 llm_judge 段。
       只有清单里的 instance_id 对得上才采信。
    例：web 试次 sdk-status-compatibility-matrix__jKXGFwL 的 result.json 里型号写的是 "judge"；按它的 instance_id baseline-web-env-902bb0de-1099877-1797346799 找到实例清单，
      返回
    {"model": "deepseek-v4.1-flash-workbuddy", "max_output_tokens": 128000}。
    """
    settings = {}
    if len(trial.parents) >= 3:
        plan = trial.parents[2] / "plan.json"
        if plan.is_file():
            data = read_json(plan)
            if isinstance(data, dict):
                settings.update(data.get("judge") or {})
    settings.update({k: v for k, v in (live_judge or {}).items() if v})

    # 暂存目录清理后，实例清单仍按同一个 instance_id 保留。
    task = Path((config.get("task") or {}).get("path") or "")
    if len(task.parents) >= 4 and task.parents[3].name == "staged":
        instance = task.parents[2].name
        path = BENCH_DIR / "scripts" / "logs" / "instances" / instance / "manifest.json"
        if path.is_file():
            manifest = read_json(path)
            if manifest.get("instance_id") == instance:
                judge = manifest.get("llm_judge") or {}
                limit = (judge.get("params") or {}).get("max_output_tokens")
                if judge.get("model"):
                    settings["model"] = judge["model"]
                if limit:
                    settings["max_output_tokens"] = limit
    return settings


def trial_profile(trial: Path, result: dict[str, Any], *, live_judge: dict | None = None) -> dict[str, Any]:
    """从一个试次读出实际使用的模型、执行框架、预算和评审设置，
      返回固定七个键的字典：model、harness、max_output_tokens、context_window、judge_model、judge_mode、judge_max_output_tokens。

    为什么要算：Harbor 配置里的 model_name 是代理别名 "solver"，不是真实型号。
    真实值优先取轨迹文件顶层 agent 段的 model_name 和 name；没有轨迹（异常退出可能留下截断的 JSON）时，
      型号退回 config.agent.kwargs.connection 的 backend_model_name，执行框架退回 result.json 的 agent_info.name，
      再退回 config.agent.import_path。
    预算两项取 config.agent.kwargs 的 model_params.max_output_tokens 和 context_window。
    评审部分只看 verifier.env 的三个键：WEB_BENCH_LLM_JUDGE_MODE（"rule_only" 表示没有评审模型）、WORKBUDDY_VERIFIER_LLM_MODEL 和 WORKBUDDY_VERIFIER_LLM_MAX_OUTPUT_TOKENS；型号是占位符 "judge" 或上限不是整数时，
      用 _judge_settings 解析。
    verifier.env 里还有 WORKBUDDY_VERIFIER_LLM_API_KEY 这样的凭据，所以不能把 env 整段抄进记录。
    轨迹只读顶层 agent 段。
    例：output/env_interface/run-20261215T145957-c68b35ec 的试次返回 {"model": "deepseek-v4.1-flash-workbuddy", "harness": "deepseek-harness", "max_output_tokens": 128000, "context_window": 250000, "judge_model": "deepseek-v4.1-flash-workbuddy", "judge_mode": "full", "judge_max_output_tokens": 128000}，
      与 run.json 里的 profile 相同。
    """
    config = result.get("config") or {}
    agent = config.get("agent") or {}
    kwargs = agent.get("kwargs") or {}
    judge = (config.get("verifier") or {}).get("env") or {}
    trajectory = trial / "agent" / "trajectory.json"
    try:
        actual = (read_json(trajectory).get("agent") or {}) if trajectory.is_file() else {}
    except json.JSONDecodeError:
        # 异常退出可能留下截断轨迹，继续从 Harbor 配置读取模型。
        actual = {}
    backend = (kwargs.get("connection") or {}).get("backend_model_name")
    model = actual.get("model_name") or backend or agent.get("model_name")
    judge_model = judge.get("WORKBUDDY_VERIFIER_LLM_MODEL")
    limit = judge.get("WORKBUDDY_VERIFIER_LLM_MAX_OUTPUT_TOKENS")
    mode = judge.get("WEB_BENCH_LLM_JUDGE_MODE")
    if mode == "rule_only":
        judge_model = limit = None
    elif judge_model == "judge" or (mode and not str(limit).isdigit()):
        settings = _judge_settings(trial, config, live_judge)
        if judge_model in (None, "judge"):
            judge_model = settings.get("model")
        if not str(limit).isdigit():
            limit = settings.get("max_output_tokens")
    return {
        "model": backend if model == "solver" else model,
        "harness": actual.get("name") or (result.get("agent_info") or {}).get("name") or agent.get("import_path"),
        "max_output_tokens": (kwargs.get("model_params") or {}).get("max_output_tokens"),
        "context_window": kwargs.get("context_window"),
        "judge_model": judge_model,
        "judge_mode": mode,
        "judge_max_output_tokens": int(limit) if str(limit).isdigit() else None,
    }


def _check_results(trial: Path) -> dict[str, bool]:
    """返回这个试次每一项检查的通过情况 {检查 ID: 是否通过}；三种来源按顺序取第一个存在的，都没有时返回空字典。

    1. verifier/evidence/eval-report.json（web 分集）：dimensions 下每组 items 的 id，status 等于 "pass" 才算通过；
    2. verifier/results.xml（office、code 分集）：JUnit 的 testcase，用原生的 parse_junit_checks 解析；
    3. verifier/test_output.txt：内容以 "{" 开头时按 JSON 读它的 tests 列表（name、passed）。
    只取 ID 和通过与否：eval-report.json 的每一项还带题干、实际输出和评分细节，test_output.txt 的每一项还带 detail，这些都不读。
    用 ID 而不用序号对齐，是因为 office 的 JUnit 用例名形如 test_atomic_check[000_output_is_valid_xlsx]，
      方括号里的序号随检查顺序变化；parse_junit_checks 去掉 "000_" 这样的前缀，只留 output_is_valid_xlsx。
    例：office 试次 channel-period-compare-L4-017__LbFikBe 返回 22 项，
      开头是 {"output_is_valid_xlsx": true, "has_2_sheets": true, ..., "settlement_gmv_26q1_spot_ch1": false, ...}。
    """
    from workbuddy_bench.env_harness.feedback import parse_junit_checks

    verifier = trial / "verifier"
    report = verifier / "evidence" / "eval-report.json"
    if report.is_file():
        dimensions = read_json(report).get("dimensions") or {}
        return {item["id"]: item["status"] == "pass" for group in dimensions.values() for item in group.get("items", [])}
    xml = verifier / "results.xml"
    if xml.is_file():
        return {row["name"]: row["passed"] for row in parse_junit_checks(xml)}
    output = verifier / "test_output.txt"
    if output.is_file():
        text = output.read_text(encoding="utf-8", errors="replace")
        if text.lstrip().startswith("{"):
            try:
                return {r["name"]: r["passed"] for r in json.loads(text).get("tests", [])}
            except json.JSONDecodeError:
                return {}
    return {}


def compare_trials(trial: Path, base: Path, manifest: dict[str, Any], *, profile: dict | None = None) -> dict[str, Any]:
    """把分支的试次（trial）与原题基线试次（base）对照，返回 {"state": ...}；state 说明能不能比、怎么比。

    只有同题、同配置、都正常完赛，比较才有意义，所以先做四道核对，任何一道不过就返回对应的状态，不带分数：
    1. execution_error：任何一侧的 result.json 里有 exception_info、error 或 verifier_error；
    2. task_mismatch：任何一侧的 task_name 不是 manifest["parent_task_id"]；
    3. configuration_mismatch：model、harness、max_output_tokens、context_window 有不一致；web 分集还要求 judge_mode 相同，
         启用了评审时再要求 judge_model、judge_max_output_tokens 相同。
       返回里带 fields（不一致的字段）和 base_profile；
    4. configuration_incomplete：上述字段有缺失。
       分支本来就不能直接比总分时，只缺评审字段不算问题，留到按检查 ID 比时再标注。
    然后读两边的 reward（verifier_result.rewards.reward，或顶层的 rewards.reward），缺一边是 ungraded。
    分支可以直接比总分（下面记作 direct）的条件：manifest 的 comparable_to_parent 为真，且 grading_compatibility 是 A 或 B。
    direct 时返回 {"state": "comparable", "base_score": 基线分, "delta": 分支分减基线分}；否则按检查 ID 比，返回
    {"state": "by_check_id", "unverified_fields": 缺失的字段, "common": {"total", "passed", "base_passed"},
    "added": {"total", "passed"}}：common 是两边都有的检查，added 是分支新增的检查。任何一侧读不到检查明细是 check_ids_unavailable。
    profile 是分支一侧已经算好的 trial_profile；省略时现算。
    """
    current, parent = (read_json(p / "result.json") for p in (trial, base))
    if any(r.get("exception_info") or r.get("error") or r.get("verifier_error") for r in (current, parent)):
        return {"state": "execution_error"}
    if any(r.get("task_name", "").split("/")[-1] != manifest["parent_task_id"] for r in (current, parent)):
        return {"state": "task_mismatch"}
    a, b = profile or trial_profile(trial, current), trial_profile(base, parent)
    required = ["model", "harness", "max_output_tokens", "context_window"]
    if manifest.get("subset") == "web":
        required.append("judge_mode")
        if a["judge_mode"] != "rule_only":
            required.extend(["judge_model", "judge_max_output_tokens"])
    missing = [k for k in required if not a[k] or not b[k]]
    mismatches = [k for k in required if k not in missing and a[k] != b[k]]
    if mismatches:
        return {"state": "configuration_mismatch", "fields": mismatches, "base_profile": b}
    direct = manifest.get("comparable_to_parent") and manifest.get("grading_compatibility") in ("A", "B")
    if missing and (direct or any(not k.startswith("judge_") for k in missing)):
        return {"state": "configuration_incomplete", "fields": missing, "base_profile": b}
    scores = [((r.get("verifier_result") or {}).get("rewards") or r.get("rewards") or {}).get("reward") for r in (current, parent)]
    if None in scores:
        return {"state": "ungraded"}
    if direct:
        return {"state": "comparable", "base_score": scores[1], "delta": round(scores[0] - scores[1], 6)}

    checks, original = _check_results(trial), _check_results(base)
    if not checks or not original:
        return {"state": "check_ids_unavailable"}
    common = checks.keys() & original.keys()
    added = checks.keys() - original.keys()
    return {
        "state": "by_check_id",
        "unverified_fields": missing,
        "common": {"total": len(common), "passed": sum(checks[k] for k in common),
                   "base_passed": sum(original[k] for k in common)},
        "added": {"total": len(added), "passed": sum(checks[k] for k in added)},
    }


def find_latest_trial(native_jobs_dir: Path, task_id: str) -> Path | None:
    """在 Harbor 的输出目录 native_jobs_dir 下，找这道题最新的试次目录；目录不存在或没有试次时返回 None。

    试次目录名是 <题目 ID 前 32 个字符>__<随机后缀>，Harbor 截到 32 个字符后还会去掉结尾的 "-" 或 "_"。
    例如 sdk-status-compatibility-matrix-L4-057 的前 32 个字符是 "sdk-status-compatibility-matrix-"，
      实际目录名是 sdk-status-compatibility-matrix__jKXGFwL。
    这里用同样的规则算出前缀，匹配 <日期目录>/<前缀>*__*，按修改时间取最新的。
    """
    if not native_jobs_dir.is_dir():
        return None
    prefix = task_id[:32].rstrip("-_")
    candidates = sorted(
        native_jobs_dir.glob(f"*/{prefix}*__*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def read_trial(
    native_jobs_dir: Path,
    task_id: str,
    *,
    feedback_mode: str = "none",
) -> dict[str, Any]:
    """读取这道题最新试次的评分与实践反馈，
      返回十一个键：reward、profile、passed、tests_passed、tests_total、trial_dir、result_path、trajectory_path、practice_feedback_path、practice_feedback、error。

    分数取试次 result.json 的 verifier_result.rewards（没有时取顶层的 rewards）；有 verifier/practice_feedback.json 时，缺的分数从它补上。
    passed 的条件是没有异常、有分数且 reward >= 1.0。
    找不到试次时返回 {"reward": None, "error": ...}。
    practice_feedback 是原生链路写好的脱敏反馈，文件里的内容只有这几种，按 mode 定：
    - "none"：只有 mode、reward、tests_passed、tests_total；
    - "check_names"：再加 failed_checks，未通过检查的名字列表，不带失败详情；
    - "sanitized_summary"：再加 failed_categories（category、summary、failed_count）和 all_passed，按能力类别归并，不含记录编号、行号或真值。
    例：{"mode": "sanitized_summary", "reward": 1.0, "tests_passed": 15, "tests_total": 15, "failed_categories": [], "all_passed": true}。
    feedback_mode 只在文件不存在时用来填 practice_feedback 的 mode。
    """
    trial_dir = find_latest_trial(native_jobs_dir, task_id)
    if trial_dir is None:
        return {"reward": None, "error": "WorkBuddy Harbor 未写入该任务的 trial 目录"}

    result_path = trial_dir / "result.json"
    result_data = read_json(result_path) if result_path.is_file() else {}
    rewards = (result_data.get("verifier_result") or {}).get("rewards") or result_data.get("rewards") or {}

    reward = rewards.get("reward")
    tests_passed = rewards.get("tests_passed")
    tests_total = rewards.get("tests_total")
    error = result_data.get("exception_info") or result_data.get("error") or result_data.get("verifier_error")

    traj = trial_dir / "agent" / "trajectory.json"
    trajectory_path = str(traj) if traj.is_file() else None

    verifier_dir = trial_dir / "verifier"
    practice_feedback: dict[str, Any] = {"mode": feedback_mode}
    practice_feedback_path: str | None = None
    if verifier_dir.is_dir():
        fb_file = verifier_dir / "practice_feedback.json"
        if fb_file.is_file():
            practice_feedback = read_json(fb_file)
            practice_feedback_path = str(fb_file)
            if reward is None:
                reward = practice_feedback.get("reward")
            if tests_passed is None:
                tests_passed = practice_feedback.get("tests_passed")
            if tests_total is None:
                tests_total = practice_feedback.get("tests_total")

    return {
        "reward": reward,
        "profile": trial_profile(trial_dir, result_data),
        "passed": bool(not error and reward is not None and float(reward) >= 1.0),
        "tests_passed": tests_passed,
        "tests_total": tests_total,
        "trial_dir": str(trial_dir),
        "result_path": str(result_path) if result_path.is_file() else None,
        "trajectory_path": trajectory_path,
        "practice_feedback_path": practice_feedback_path,
        "practice_feedback": practice_feedback,
        "error": error,
    }
