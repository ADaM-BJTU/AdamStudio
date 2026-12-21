"""证据层：把评测 output/ 下的原生试次目录读成"证据包"，只带可以交给评估 Agent 的字段。

一个原生试次目录（Harbor 布局）在磁盘上是：

    output/<批次>/native/<时间>/<试次名>__<后缀>/
    ├── result.json              得分、异常、agent 的配置与用量
    ├── agent/trajectory.json    轨迹（ATIF：steps[]）
    ├── agent/dsh-output.jsonl   deepseek 框架另存的工具结果与最终回复（有则读）
    └── verifier/                判分输出；逐项结果按评测各有落点，见 _read_checks

result.json 的 config 里存着运行时的环境变量（含凭据），所以证据包只按白名单取字段：
config.agent 的 import_path、model_name、kwargs.model_params.max_output_tokens、kwargs.context_window，其余一律不读。

例：pack() 对 PASS3 里的一个 code 试次返回（节选）

    {'trial': 'r3-c12-polluted__erGn4QZ', 'task_id': 'testing-medium-format_errors',
     'branch_id': 'testing-medium-format_errors-polluted_legacy_suite_and_coupled_bugs',
     'model': {'name': 'deepseek-v4.1-flash-workbuddy', 'harness': 'DshAgent', 'max_output_tokens': 50000},
     'outcome': {'reward': 0.6, 'termination': 'completed'},
     'checks': [{'id': 'mapping subclass with %% percent literal mishandled', 'passed': False, 'detail': '…'}, …],
     'behavior': {'steps': 7, 'tool_calls': 23, 'final_message': '…'}, 'noise': []}

试次归属（task_id、branch_id）由 TrialIndex 判定，规则见 TrialIndex 的说明。
上游是 dossier.py（把证据包写进卷宗）、prescriptions.py（核对诊断引用）、testrun.py（新建试次的证据包）和 settle.py（用失败项判断信息增量）。
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from typing import Any

# 遍历 output/ 时不进入的目录：要么是容器挂载的源码和依赖（几十万个小文件），要么与判分证据无关。
PRUNE = frozenset({
    "agent", "verifier", "artifacts", "trajectory", "trainer", "branches", "environment", "tests", "solution",
    "dsh-home", "proxy-logs", "node_modules", ".venv", ".venv-acceptance-poetry", ".venv-acceptance-fastapi096",
    ".git", "__pycache__", ".workspace", "dsh-output", "evidence",
})
# 单个字段保留的字符上限：失败项的说明、异常信息、模型的话各不相同。
DETAIL_LIMIT = 240
EXCEPTION_LIMIT = 300
MESSAGE_LIMIT = 4000
ARG_LIMIT = 800
RESULT_LIMIT = 1000
THOUGHT_LIMIT = 1200
# 改文件的工具名（小写）：用来数模型改了几次文件。
WRITE_TOOLS = frozenset({"edit", "write", "multiedit", "create", "patch", "notebook_edit", "str_replace_editor",
                         "create_file", "str_replace_based_edit_tool"})
# 几类有含义的动作：在工具名和参数里找这些写法，一次调用每类至多计一次。
# test_run 是跑测试，network 是联网或装依赖，search 是在仓库里搜。
ACTION_PATTERNS = {
    "test_run": re.compile(r"\b(pytest|unittest|npm (?:run )?test|node --test|go test|cargo test|jest|vitest|playwright test|check\.py)\b"),
    "network": re.compile(r"\b(curl|wget|pip3? install|npm (?:i|install|ci)\b|apt(?:-get)?\b|git clone|urlopen|requests\.get|httpx)\b|https?://"),
    "search": re.compile(r"\b(rg|grep|ack|fd|find)\b"),
}


def output_root(repo_root, benchmark) -> Path:
    """评测全部生成物的根目录 <项目根>/benchmarks/<评测>/output。"""
    return (Path(repo_root) / "benchmarks" / benchmark / "output").resolve()


def evolution_root(repo_root, benchmark) -> Path:
    """主动评测的生成物目录 output/evolution/：每轮一个子目录，外加 knowledge/（三本账）与 staging/（题包草稿副本）。"""
    return output_root(repo_root, benchmark) / "evolution"


def knowledge_root(repo_root, benchmark) -> Path:
    """三本账（缺口、经验、假设）所在的目录 output/evolution/knowledge/。"""
    return evolution_root(repo_root, benchmark) / "knowledge"


def _load(path: Path) -> Any:
    """读一个小 JSON 文件；不存在、不是 UTF-8、不是合法 JSON 或超过 8 MiB 时返回 None。"""
    try:
        if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _cut(value: Any, limit: int) -> str:
    """把任意值写成不超过 limit 个字符的文本；超长时末尾加省略号。"""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _minutes(start: Any, finish: Any) -> float | None:
    """两个 ISO 时间戳之间的分钟数；任一缺失或格式不对时返回 None。例：'…T01:00:00Z' 与 '…T01:30:00Z' 之间是 30.0。"""
    try:
        a = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(finish).replace("Z", "+00:00"))
        return round((b - a).total_seconds() / 60, 1)
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> float | None:
    """只接受有限的数值，其余（None、NaN、字符串）记为 None。"""
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None


def _model_name(agent_cfg: dict[str, Any]) -> str:
    """试次实际使用的模型号。

    result.json 的 config.agent.model_name 有时是模型路由的别名（例：'solver'），这时真实模型号记在 kwargs.connection.backend_model_name。
    connection 里还有代理地址等不该外传的字段，所以只取 backend_model_name 这一个。
    例：model_name='solver'、backend_model_name='<模型号>' 时返回 '<模型号>'；两者相同时返回 model_name；都没有时返回空串。
    """
    kwargs = agent_cfg.get("kwargs") or {}
    connection = kwargs.get("connection") if isinstance(kwargs, dict) else None
    backend = str(connection.get("backend_model_name") or "") if isinstance(connection, dict) else ""
    return backend or str(agent_cfg.get("model_name") or "")


def _classify(target: str) -> tuple[str | None, str]:
    """把别名表或批次规则里的目标值写成 (分支号, 类别)：空串是原题，legacy:: 开头是旧布局的变体，其余是现有分支。

    例：_classify('') 得 (None, 'base')；_classify('legacy::<目录名>') 得 ('legacy::<目录名>', 'legacy')；_classify('<分支号>') 得 ('<分支号>', 'branch')。
    """
    if not target:
        return None, "base"
    return target, ("legacy" if target.startswith("legacy::") else "branch")


class TrialIndex:
    """一个评测全部原生试次的索引：每条记录说明这个试次属于哪道题、哪个分支。

    判定一个试次属于哪个分支（branch_id），按优先级依次看：
    1. 上级目录里的 run.json 记录的 branch_id（经统一接口提交的运行）；
    2. 相对 output/ 的路径段里出现已知分支号（例：output/<批次>/<分支号>/native/…）；
    3. 试次目录名以别名表里的某个别名开头：有些批次把试次按别名放（例：r2-c01-dotseg__PqQogs4），
       路径里没有分支号、题名又是原题号，只凭目录分不出来；别名表由调用方给，值是分支号，空串表示原题；
    4. 批次规则：试次名就是原题号时，只有批次目录名能说明跑的是哪个分支（例：output/<收紧批次>/web/native/…/<原题号>__xxxx），
       规则是 {batch: 批次目录名前缀, task: 题号, trial: 试次名前缀（可省）, branch: 分支号}；
    5. 路径段以"<题号>__"开头：旧布局的变体目录，记成 legacy::<目录名>；
    6. 都不是：原题试次，branch_id 为 None。

    例：别名表里有 {'r2-c01-dotseg': '<题号>-dot_segments_and_root_negation', 'r2-b': ''} 时，
        r2-c01-dotseg__PqQogs4 归到那个难分支，r2-bc01-abspath__gg9xm5h 归为原题试次（'r2-c01-dotseg' 比 'r2-b' 长，先比长的）。
    """

    def __init__(self, repo_root, benchmark, branch_ids: set[str], aliases: dict[str, str] | None = None,
                 batch_rules: list[dict[str, str]] | None = None):
        self.root = output_root(repo_root, benchmark)
        self.branch_ids = set(branch_ids)
        # 长的别名先比：'r2-c01-dotseg' 要排在 'r2-b' 前面。
        self.aliases = sorted((aliases or {}).items(), key=lambda kv: -len(kv[0]))
        self.batch_rules = [r for r in (batch_rules or []) if isinstance(r, dict) and r.get("batch")]
        self.rows: list[dict[str, Any]] = []

    def build(self) -> "TrialIndex":
        """遍历 output/，把每个试次目录记成一行；重复调用只在第一次时遍历。"""
        if self.rows:
            return self
        for cur, dirs, files in os.walk(self.root, followlinks=False):
            if "result.json" in files and ("agent" in dirs or "verifier" in dirs):
                dirs[:] = []
                row = self._row(Path(cur))
                if row:
                    self.rows.append(row)
                continue
            dirs[:] = sorted(d for d in dirs if d not in PRUNE)
        self.rows.sort(key=lambda r: (r["task_id"] or "", r["started"] or ""))
        return self

    def _row(self, trial_dir: Path) -> dict[str, Any] | None:
        """把一个试次目录整理成索引行；result.json 读不出或没有题名时返回 None。"""
        result = _load(trial_dir / "result.json")
        if not isinstance(result, dict):
            return None
        task_id = str(result.get("task_name") or "").split("/")[-1]
        if not task_id:
            return None
        try:
            rel = trial_dir.relative_to(self.root)
        except ValueError:
            return None
        parts = rel.parts
        branch_id, kind = None, "base"
        decided = False
        # 1. 上级目录的 run.json。
        for parent in trial_dir.parents:
            if parent == self.root:
                break
            run = _load(parent / "run.json")
            if isinstance(run, dict) and run.get("branch_id"):
                branch_id, kind, decided = str(run["branch_id"]), "branch", True
                break
        # 2. 路径段里的已知分支号。
        if not decided:
            for part in parts[:-1]:
                if part in self.branch_ids:
                    branch_id, kind, decided = part, "branch", True
                    break
        # 3. 试次目录名的别名。
        if not decided:
            for alias, target in self.aliases:
                if trial_dir.name.startswith(alias):
                    branch_id, kind = _classify(target)
                    decided = True
                    break
        # 4. 批次规则。
        if not decided:
            for rule in self.batch_rules:
                if rule.get("task") and rule["task"] != task_id:
                    continue
                if rule.get("trial") and not trial_dir.name.startswith(rule["trial"]):
                    continue
                if any(part.startswith(rule["batch"]) for part in parts[:-1]):
                    branch_id, kind = _classify(str(rule.get("branch") or ""))
                    decided = True
                    break
        # 5. 旧布局的变体目录。
        if not decided:
            for part in parts[:-1]:
                if part.startswith(f"{task_id}__"):
                    branch_id, kind = f"legacy::{part}", "legacy"
                    break
        rewards = (result.get("verifier_result") or {}).get("rewards") or result.get("rewards") or {}
        agent_cfg = (result.get("config") or {}).get("agent") or {}
        params = (agent_cfg.get("kwargs") or {}).get("model_params") or {}
        return {
            "trial": trial_dir.name,
            "dir": trial_dir,
            "rel": "/".join(parts),
            "task_id": task_id,
            "branch_id": branch_id,
            "kind": kind,
            "reward": _number(rewards.get("reward")),
            "started": str(result.get("started_at") or ""),
            "model": _model_name(agent_cfg),
            "max_output": params.get("max_output_tokens") if isinstance(params.get("max_output_tokens"), int) else None,
        }

    def row_for(self, trial_dir: Path) -> dict[str, Any] | None:
        """给一个刚跑完的试次目录判归属（规则同上，主要靠它上级目录里的 run.json）；读不出 result.json 时返回 None。

        例：output/runs/<run_id>/native/<时间>/<试次名>/ 的上级 run.json 记着 branch_id，返回的那一行 branch_id 就是它。
        """
        return self._row(Path(trial_dir))

    def for_task(self, task_id: str) -> list[dict[str, Any]]:
        """一道题的全部试次行，按时间从旧到新。"""
        return [r for r in self.rows if r["task_id"] == task_id]


def _read_checks(verifier_dir: Path) -> list[dict[str, Any]]:
    """读出逐项判分结果，每一项是 {id, label, passed, detail}；读不出任何一种格式时返回空列表。

    四种落点，按 specificity 依次尝试：
    - evidence/eval-report.json（Web 的取证报告）：dimensions.<组>.items[]，passed 与 status 二选一有；
    - results.xml（JUnit）：每个 testcase 一项，带 failure 或 error 子节点的算失败；
    - test_output.txt（JSON）：tests[]，每项 name、passed、detail；文件前面可能还有别的输出，所以从第一个 "{" 开始解析；
    - ctrf.json（Terminal-Bench 的官方结果）：results.tests[]，status 为 passed 的算通过。
    """
    report = _load(verifier_dir / "evidence" / "eval-report.json")
    if isinstance(report, dict) and isinstance(report.get("dimensions"), dict):
        checks = []
        for group, block in report["dimensions"].items():
            items = block.get("items") if isinstance(block, dict) else block
            for item in items or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                passed = item.get("passed")
                if passed is None:
                    passed = str(item.get("status") or "").lower() in ("pass", "passed", "ok")
                checks.append({"id": _cut(item["id"], 160), "label": _cut(item.get("label") or "", 160),
                               "passed": bool(passed), "detail": _cut(item.get("actual") or item.get("description") or "", DETAIL_LIMIT)})
        if checks:
            return checks
    xml_path = verifier_dir / "results.xml"
    if xml_path.is_file():
        try:
            checks = []
            for case in ET.parse(xml_path).getroot().iter("testcase"):
                bad = case.find("failure")
                if bad is None:
                    bad = case.find("error")
                detail = "" if bad is None else (bad.get("message") or bad.text or "")
                checks.append({"id": _cut(case.get("name") or "", 160), "label": _cut(case.get("classname") or "", 160),
                               "passed": bad is None, "detail": _cut(detail, DETAIL_LIMIT)})
            if checks:
                return checks
        except (ET.ParseError, OSError):
            pass
    txt_path = verifier_dir / "test_output.txt"
    if txt_path.is_file():
        try:
            text = txt_path.read_text(encoding="utf-8", errors="replace")
            start = text.find("{")
            data = json.loads(text[start:]) if start >= 0 else None
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and isinstance(data.get("tests"), list):
            return [{"id": _cut(t.get("name") or "", 160), "label": "", "passed": bool(t.get("passed")),
                     "detail": _cut(t.get("detail") or "", DETAIL_LIMIT)} for t in data["tests"] if isinstance(t, dict)]
    ctrf = _load(verifier_dir / "ctrf.json")
    if isinstance(ctrf, dict) and isinstance((ctrf.get("results") or {}).get("tests"), list):
        return [{"id": _cut(t.get("name") or "", 160), "label": "", "passed": str(t.get("status") or "").lower() == "passed",
                 "detail": _cut(t.get("message") or "", DETAIL_LIMIT)} for t in ctrf["results"]["tests"] if isinstance(t, dict)]
    return []


def _dsh_events(agent_dir: Path) -> dict[str, Any]:
    """读 deepseek 框架另存的 dsh-output.jsonl：返回 {"results": {调用编号: 结果}, "final": {"reason", "text"}}；没有这个文件时各项为空。"""
    out: dict[str, Any] = {"results": {}, "final": None}
    path = agent_dir / "dsh-output.jsonl"
    if not path.is_file():
        return out
    try:
        with path.open("r", encoding="utf-8", errors="replace") as src:
            for line in src:
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                if ev.get("type") == "tool_result" and ev.get("callId"):
                    out["results"][str(ev["callId"])] = ev.get("result")
                elif ev.get("type") == "final":
                    out["final"] = {"reason": ev.get("reason"), "text": ev.get("text")}
    except OSError:
        pass
    return out


def _behavior(trial_dir: Path) -> dict[str, Any]:
    """从轨迹文件整理行为特征：步数、工具调用序列与计数、改文件次数、几类动作的次数、最后一句回复、终止原因。

    轨迹文件读不出时各项为空值，不抛错：环境启动失败的试次本来就没有轨迹。
    """
    data = _load(trial_dir / "agent" / "trajectory.json")
    out: dict[str, Any] = {"steps": 0, "tool_calls": 0, "tools": {}, "tool_sequence": [], "final_message": "",
                           "final_reason": None, "reasoning_tokens": None, "tool_errors": None, "writes": 0,
                           "actions": {"test_run": 0, "network": 0, "search": 0}}
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return out
    names: list[str] = []
    final_message = ""
    for step in data["steps"]:
        if not isinstance(step, dict):
            continue
        calls = step.get("tool_calls") or []
        if step.get("message") and not calls:
            final_message = str(step["message"])
        for call in calls:
            if not isinstance(call, dict):
                continue
            name = str(call.get("function_name") or "")
            names.append(name)
            out["writes"] += name.lower() in WRITE_TOOLS
            # 按工具名和参数里出现的命令，数几类有含义的动作（一次调用每类至多计一次）。
            arguments = call.get("arguments")
            text = (name + " " + (arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False))).lower()
            for action, pattern in ACTION_PATTERNS.items():
                if pattern.search(text):
                    out["actions"][action] += 1
    extra = ((data.get("final_metrics") or {}).get("extra") or {}) if isinstance(data.get("final_metrics"), dict) else {}
    counts: dict[str, int] = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    out.update({
        "steps": len(data["steps"]),
        "tool_calls": len(names),
        "tools": dict(sorted(counts.items(), key=lambda kv: -kv[1])),
        "tool_sequence": names[:200],
        "final_message": _cut(final_message, MESSAGE_LIMIT),
        "final_reason": (extra.get("final_reason") or {}).get("kind") if isinstance(extra.get("final_reason"), dict) else None,
        "reasoning_tokens": extra.get("reasoning_tokens"),
        "tool_errors": extra.get("tool_errors"),
    })
    dsh = _dsh_events(trial_dir / "agent")
    if not out["final_message"] and dsh["final"]:
        out["final_message"] = _cut(dsh["final"].get("text") or "", MESSAGE_LIMIT)
    return out


def features(behavior: dict[str, Any]) -> dict[str, int]:
    """把一份行为特征摊平成"特征名 → 次数"的表，供两臂比较（见 settle.behavior_shift）。

    特征名有四类：steps、tool_calls、writes；tool_<工具名>（各工具的调用次数）；test_run、network、search（动作次数）。
    例：features({'steps': 12, 'tool_calls': 30, 'writes': 2, 'tools': {'bash': 20, 'read': 8}, 'actions': {'test_run': 0, 'network': 3, 'search': 5}})
        得到 {'steps': 12, 'tool_calls': 30, 'writes': 2, 'tool_bash': 20, 'tool_read': 8, 'test_run': 0, 'network': 3, 'search': 5}。
    """
    behavior = behavior or {}
    out = {"steps": int(behavior.get("steps") or 0), "tool_calls": int(behavior.get("tool_calls") or 0), "writes": int(behavior.get("writes") or 0)}
    for name, count in (behavior.get("tools") or {}).items():
        out[f"tool_{name}"] = int(count or 0)
    for name, count in (behavior.get("actions") or {}).items():
        out[str(name)] = int(count or 0)
    return out


def noise_codes(result: dict[str, Any], behavior: dict[str, Any], max_output: int | None) -> list[str]:
    """列出让这个试次"不能当成有效成绩"的原因；空列表表示成绩可用。

    例：轨迹记着终止原因是 max-tokens，得到 ['truncation']；agent 执行阶段抛 AgentTimeoutError，得到 ['timeout']。
    """
    codes: list[str] = []
    exc = result.get("exception_info") or {}
    etype = str(exc.get("exception_type") or "") if isinstance(exc, dict) else ""
    text = str(exc.get("exception_message") or "").lower() if isinstance(exc, dict) else ""
    if etype == "AgentTimeoutError" or "agenttimeout" in text:
        codes.append("timeout")
    if etype.startswith("Environment") and ("timeout" in etype.lower() or "timeout" in text):
        codes.append("env_start_timeout")
    elif etype.startswith("Environment"):
        codes.append("env_error")
    agent_result = result.get("agent_result") or {}
    out_tok = int(agent_result.get("n_output_tokens") or 0) if isinstance(agent_result, dict) else 0
    reason = behavior.get("final_reason")
    # n_output_tokens 是全部步骤的累计输出，max_output_tokens 是单步上限，两者不能直接比：
    # 例：一个 188 步的试次累计输出 10 万 token，每步都远低于 5 万的上限，它没有截断。
    # 所以以轨迹记的终止原因为准；轨迹没有终止原因时，只有单步试次才能拿累计值比上限。
    per_step_only = not reason and (behavior.get("steps") or 0) <= 1
    if reason in ("max-tokens", "max_tokens", "length") or (per_step_only and max_output and out_tok >= int(max_output * 0.98)):
        codes.append("truncation")
    if "browsertype.launch" in text or "playwright._impl._errors" in text:
        codes.append("playwright_boot")
    if "requires-python" in text or "no module named pytest" in text:
        codes.append("python_runtime_constraint")
    if etype and not codes:
        codes.append("agent_error")
    error_text = str(result.get("error") or "").strip()
    if error_text and not codes:
        codes.append("execution_exception")
    return sorted(set(codes))


def termination(codes: list[str], reward: float | None) -> str:
    """把噪声码归成一个终止原因，供人阅读。例：['truncation'] → 'truncated'；[] 且有分 → 'completed'。"""
    for code, label in (("env_start_timeout", "env_start_timeout"), ("env_error", "env_error"), ("timeout", "timeout"),
                        ("truncation", "truncated"), ("agent_error", "agent_error"), ("execution_exception", "error")):
        if code in codes:
            return label
    return "completed" if reward is not None else "unscored"


def pack(row: dict[str, Any]) -> dict[str, Any]:
    """把索引行对应的试次目录读成证据包（字段见模块说明）。只读白名单字段，不带 config 里的环境变量。"""
    trial_dir: Path = row["dir"]
    result = _load(trial_dir / "result.json") or {}
    agent_cfg = ((result.get("config") or {}).get("agent") or {})
    kwargs = agent_cfg.get("kwargs") or {}
    params = kwargs.get("model_params") or {}
    rewards = (result.get("verifier_result") or {}).get("rewards") or result.get("rewards") or {}
    reward = _number(rewards.get("reward"))
    harness = str(agent_cfg.get("import_path") or "").split(":")[-1]
    behavior = _behavior(trial_dir)
    max_output = params.get("max_output_tokens") if isinstance(params.get("max_output_tokens"), int) else None
    codes = noise_codes(result, behavior, max_output)
    agent_result = result.get("agent_result") or {}
    exc = result.get("exception_info") or {}
    return {
        "trial": row["trial"],
        "rel": row["rel"],
        "task_id": row["task_id"],
        "branch_id": row["branch_id"],
        "date": str(result.get("started_at") or "")[:19],
        "duration_min": _minutes(result.get("started_at"), result.get("finished_at")),
        "model": {
            "name": _model_name(agent_cfg),
            "harness": harness,
            "max_output_tokens": max_output,
            "context_window": kwargs.get("context_window") if isinstance(kwargs.get("context_window"), int) else None,
        },
        "outcome": {
            "reward": reward,
            "tests_passed": rewards.get("tests_passed") if isinstance(rewards.get("tests_passed"), int) else None,
            "tests_total": rewards.get("tests_total") if isinstance(rewards.get("tests_total"), int) else None,
            "termination": termination(codes, reward),
            "exception_type": str(exc.get("exception_type") or "") if isinstance(exc, dict) else "",
            "exception_message": _cut(exc.get("exception_message") or "", EXCEPTION_LIMIT) if isinstance(exc, dict) else "",
        },
        "checks": _read_checks(trial_dir / "verifier"),
        "behavior": behavior,
        "usage": {
            "input_tokens": agent_result.get("n_input_tokens") if isinstance(agent_result, dict) else None,
            "cache_tokens": agent_result.get("n_cache_tokens") if isinstance(agent_result, dict) else None,
            "output_tokens": agent_result.get("n_output_tokens") if isinstance(agent_result, dict) else None,
            "cost_usd": _number(agent_result.get("cost_usd")) if isinstance(agent_result, dict) else None,
        },
        "noise": codes,
    }


def failed_checks(evidence: dict[str, Any]) -> list[str]:
    """证据包里没通过的检查项名称。例：C12 的一个试次得到 ['mapping subclass with %% percent literal mishandled', …]。"""
    return [c["id"] for c in evidence.get("checks") or [] if not c.get("passed")]


def transcript(trial_dir: Path, budget: int = 60000) -> str:
    """把一份轨迹写成人和模型都能读的文本：每一步的思考、回复、工具调用及其结果。

    工具结果优先取轨迹里的 observation；deepseek 框架的轨迹不带结果，改从 dsh-output.jsonl 按调用编号对回来。
    每一段都截断，全文不超过 budget 个字符，超出时在末尾注明。
    例：一步是"先看看目录"→调用 bash(ls)→输出 a.txt，写成：
        [步骤 3] 思考: 先看看目录
        调用 bash {"command": "ls"}
        结果 a.txt
    """
    data = _load(trial_dir / "agent" / "trajectory.json")
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return "（没有可读的轨迹文件）\n"
    dsh = _dsh_events(trial_dir / "agent")
    lines: list[str] = [f"# 轨迹 {trial_dir.name}", ""]
    used = 0
    for index, step in enumerate(data["steps"], 1):
        if not isinstance(step, dict):
            continue
        block: list[str] = [f"[步骤 {index}]"]
        if step.get("source") == "user":
            block.append("题目: " + _cut(step.get("message") or "", MESSAGE_LIMIT))
        else:
            if step.get("reasoning_content"):
                block.append("思考: " + _cut(step["reasoning_content"], THOUGHT_LIMIT))
            if step.get("message") and not step.get("tool_calls"):
                block.append("回复: " + _cut(step["message"], MESSAGE_LIMIT))
        observations = {}
        for item in ((step.get("observation") or {}).get("results") or []):
            if isinstance(item, dict):
                text = item.get("content")
                if isinstance(text, list):
                    text = "\n".join(str(p.get("text") if isinstance(p, dict) else p) for p in text)
                observations[str(item.get("source_call_id") or "")] = text
        for call in step.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            name = call.get("function_name")
            block.append(f"调用 {name} {_cut(call.get('arguments') or {}, ARG_LIMIT)}")
            call_id = str(call.get("tool_call_id") or "")
            result_text = observations.get(call_id)
            if result_text is None:
                result_text = dsh["results"].get(call_id)
            if result_text is not None:
                block.append("结果 " + _cut(result_text, RESULT_LIMIT))
        text = "\n".join(block) + "\n"
        if used + len(text) > budget:
            lines.append(f"（轨迹过长，已省略第 {index} 步之后的 {len(data['steps']) - index + 1} 步）")
            break
        lines.append(text)
        used += len(text)
    if dsh["final"]:
        lines.append("最终回复: " + _cut(dsh["final"].get("text") or "", MESSAGE_LIMIT))
    return "\n".join(lines)
