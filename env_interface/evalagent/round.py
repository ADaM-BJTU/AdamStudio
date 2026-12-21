"""一轮主动评测：对每个对象依次做卷宗、诊断、开方、构建、测试、结算，产出 round.json。

对象（target）是要诊断的环境：原题（只有 task_id）或一个已有分支（另有 branch_id）。
每个对象的六步与落盘（<项目根>/benchmarks/<评测>/output/evolution/<轮次号>/objects/<对象名>/）：

    ├── dossier/            卷宗（只读证据，见 dossier.py）
    ├── diagnose.json       缺口报告、引用核对结果、这次调用的 token 与用时
    ├── prescriptions.json  处方集合
    ├── <处方名>/
    │   ├── build.json      门禁日志（见 build.py）
    │   ├── test/           试次（见 testrun.py）
    │   └── settle.json     结算（见 settle.py）
    └── target.json         这个对象的汇总

每一步都先落盘再进下一步，所以中断后用同一个轮次号重跑会接着做：已经有产物的步骤直接读文件。
要重做某一步用 --redo 指定它（例：--redo build 会重新构建并重新测试）。

两条及格线（thresholds）在阶段结束时评，用来决定评估 Agent 换不换模型：
- 诊断：全部对象合计的引用可核实率；
- 构建：过全部门禁的处方占全部处方的比例（另列"要写新代码的处方"这一档的比例和修补轮数）。

上游是 __main__.py；下游是本包其余模块、registry.api 和 tools.metrics（评估 Agent 的 token 折算成本）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
import time
from typing import Any

import yaml

from tools.metrics import PricingTable
from tools.records import new_id, read_json, write_json, write_text
from ..registry import REPO_ROOT, api
from . import agent, build, dossier, evidence, prompts, settle, testrun
from .dossier import tasks_root
from .knowledge import Knowledge
from .prescriptions import BehaviorReport, GapReport, Prescription, PrescriptionSet, parse, verify_behavior_report, verify_citations

STEPS = ("dossier", "diagnose", "propose", "build", "test", "review")
# 两条及格线：引用可核实率下限、过门禁的处方比例下限。
DIAGNOSIS_RATE = 0.7
BUILD_RATE = 0.5
# 一次评估 Agent 调用的等待上限（秒）：构建阶段要读不少源码，给得宽一些。
ASK_TIMEOUT_SEC = 1500
BUILD_TIMEOUT_SEC = 1800
# 核对引文时读轨迹的字符上限（写进卷宗的轨迹上限是 6 万，这里要读整份）。
TRANSCRIPT_CHECK_BUDGET = 600_000
# 得分上得出了结论的信息类型（旧一轮的汇总里没有 informative 字段时，按它来数有信息增量的处方）。
CONCLUSIVE = settle.CONCLUSIVE


class SchedulePaused(RuntimeError):
    """有试次超过等待上限仍在后台运行：这条处方的测试先停在这里，下次从 trials.json 接着等。"""


class AskFailed(ValueError):
    """评估 Agent 两次都没给出合规的结果；calls 是两次调用的记账。"""

    def __init__(self, message: str, calls: list[dict[str, Any]]):
        super().__init__(message)
        self.calls = calls


@dataclass
class Context:
    """一轮运行的固定参数。solver 是被测模型的名字：不给时取这道题最近一次试次记录的模型名。"""

    benchmark: str
    round_id: str
    work: Path
    runner: agent.Runner
    steps: frozenset[str] = frozenset(STEPS)
    redo: frozenset[str] = frozenset()
    k: int = 3
    max_rx: int = 2
    min_new: int = 1
    repair_rounds: int = 2
    max_wait_sec: float = 5400
    lock_wait_sec: float = 3600
    # 模型通道不可用（额度、频率限制、账户被限制）时最多等这么久再放弃，评估 Agent 的调用和被测试次都适用。
    outage_wait_sec: float = 21600
    solver: str = ""

    @property
    def staging_root(self) -> Path:
        """题包草稿副本的根目录 output/evolution/staging/（构建阶段的 Agent 只能改这里）。"""
        return evidence.evolution_root(REPO_ROOT, self.benchmark) / "staging"

    @property
    def book(self) -> Knowledge:
        """三本账（每次读磁盘上的最新内容，避免几处各改各的）。"""
        return Knowledge(evidence.knowledge_root(REPO_ROOT, self.benchmark))


def load_plan(path: Path, stage: str) -> list[dict[str, Any]]:
    """读试点计划里某个阶段的对象列表；每一项是 {'task_id': …, 'branch_id': … 或 None}。

    计划文件（YAML）的形状：
        stages:
          base:
            - {task_id: <题号>}
          branch:
            - {task_id: <题号>, branch_id: <分支号>}
    """
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    items = (data.get("stages") or {}).get(stage)
    if not isinstance(items, list) or not items:
        raise ValueError(f"计划 {path} 里没有阶段 {stage!r} 的对象")
    out = []
    for item in items:
        if not isinstance(item, dict) or not item.get("task_id"):
            raise ValueError(f"计划 {path} 的 {stage!r} 里有一项没写 task_id")
        out.append({"task_id": str(item["task_id"]), "branch_id": item.get("branch_id") or None})
    return out


def load_attribution(benchmark: str) -> tuple[dict[str, str], list[dict[str, str]]]:
    """读试次归属表 <评测>/task-packages/plans/evalagent-aliases.json，返回 (试次名别名表, 批次规则列表)；文件不存在时都是空的。

    文件的形状：{"trials": {<试次名前缀>: <分支号，空串表示原题>}, "batches": [{batch, task, trial, branch}]}，规则见 evidence.TrialIndex。
    """
    path = tasks_root(benchmark) / "plans" / "evalagent-aliases.json"
    data = read_json(path) if path.is_file() else {}
    if not isinstance(data, dict):
        return {}, []
    trials = data.get("trials")
    batches = data.get("batches")
    aliases = {str(k): str(v) for k, v in trials.items()} if isinstance(trials, dict) else {}
    rules = [{str(k): str(v) for k, v in rule.items()} for rule in batches if isinstance(rule, dict)] if isinstance(batches, list) else []
    return aliases, rules


def build_index(benchmark: str, targets: list[dict[str, Any]]) -> evidence.TrialIndex:
    """给这轮要处理的对象建试次索引：分支号取这几道题的全部分支，归属规则取评测的归属表。"""
    branch_ids = {b["branch_id"] for t in targets for b in api.list_branches(benchmark, t["task_id"])}
    aliases, rules = load_attribution(benchmark)
    return evidence.TrialIndex(REPO_ROOT, benchmark, branch_ids, aliases=aliases, batch_rules=rules).build()


def latest_model(index: evidence.TrialIndex, task_id: str) -> str:
    """一道题最近一次试次记录的被测模型名；没有试次时返回空串。"""
    rows = [r for r in index.for_task(task_id) if r.get("model")]
    return rows[-1]["model"] if rows else ""


def object_name(target: dict[str, Any]) -> str:
    """对象在磁盘上的目录名：分支用分支号，原题用题号。"""
    return target.get("branch_id") or target["task_id"]


def price(tokens: dict[str, Any], model: str) -> float | None:
    """按单价表把 token 数折算成美元成本；模型没有单价时返回 None。"""
    _, rate = PricingTable.load().match(model)
    if rate is None:
        return None
    return rate.cost_usd(int(tokens.get("input") or 0), int(tokens.get("cache") or 0), 0, int(tokens.get("output") or 0))


def _call_record(outcome: dict[str, Any]) -> dict[str, Any]:
    """一次评估 Agent 调用的记账：token、用时、折算成本、工具调用数、是否成功；不带回复正文。"""
    return {"ok": outcome["ok"], "timed_out": outcome["timed_out"], "duration_sec": outcome["duration_sec"], "tokens": outcome["tokens"],
            "cost_usd": price(outcome["tokens"], outcome["model"]), "tool_calls": len(outcome["tool_calls"]), "log": outcome["log"],
            "model": outcome["model"], "channel": outcome["channel"]}


def _tokens_minutes(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """几次调用合计的 token、分钟与成本。"""
    total = {"input": 0, "output": 0, "reasoning": 0, "cache": 0}
    for call in calls:
        for key in total:
            total[key] += int((call.get("tokens") or {}).get(key) or 0)
    costs = [c["cost_usd"] for c in calls if c.get("cost_usd") is not None]
    return {"tokens": total, "calls": len(calls), "minutes": round(sum(float(c.get("duration_sec") or 0) for c in calls) / 60, 1),
            "cost_usd": round(sum(costs), 6) if costs else None}


def _call(ctx: Context, name: str, prompt: str, label: str, timeout_sec: float = ASK_TIMEOUT_SEC) -> dict[str, Any]:
    """调一次评估 Agent（或构建阶段的 Agent）；通道不可用（额度用完、频率限制、账户被限制）时等到恢复再调，不把这种失败当成交付失败。

    返回一次调用的结果（agent.Runner.run 的返回值）。等待的总时长不超过 ctx.outage_wait_sec，超了就把最后一次的结果返回。
    """
    waited = 0.0
    while True:
        outcome = ctx.runner.run(name, prompt, label=label, timeout_sec=timeout_sec)
        outages = [c for c in outcome["tool_calls"] if c[1] == "error" and "provider." in c[2] and ("quota" in c[2] or "auth" in c[2])]
        if not outages or waited >= ctx.outage_wait_sec:
            return outcome
        pause = min(testrun.outage_pause(outages[0][2]), ctx.outage_wait_sec - waited)
        time.sleep(pause)
        waited += pause


def _ask(ctx: Context, prompt: str, label: str, validate) -> tuple[Any, list[dict[str, Any]]]:
    """调一次评估 Agent 并校验产出；不合规时把原因告诉它重试一次。返回 (校验后的对象, 调用记账列表)。

    validate 接收解析出的 JSON，返回校验后的对象，不合规时抛 ValueError。
    两次都不合规时抛 AskFailed，消息是两次的原因。通道不可用的调用不计入这两次（见 _call）。
    """
    reasons: list[str] = []
    calls: list[dict[str, Any]] = []
    attempt = 1
    while True:
        text = prompt if attempt == 1 else (
            prompt + "\n\n你上一次的输出不合要求：" + reasons[-1] + "\n请重新只输出符合格式的 JSON 对象。")
        outcome = _call(ctx, "evaluator", text, label)
        calls.append(_call_record(outcome))
        try:
            if outcome["json"] is None:
                raise ValueError("回复里没有合法的 JSON 对象")
            return validate(outcome["json"]), calls
        except ValueError as exc:
            reasons.append(str(exc)[:800])
        if attempt >= 2:
            raise AskFailed("；".join(reasons), calls)
        attempt += 1


def transcript_loader(benchmark: str, doss_dir: Path):
    """返回一个按试次名取轨迹全文的函数，给引用核对用：试次目录的位置从卷宗的 trials.json 里查。

    核对引文要读整份轨迹，所以上限比写进卷宗的大得多；同一个试次只读一次。
    """
    root = evidence.output_root(REPO_ROOT, benchmark)
    rels = {p["trial"]: p["rel"] for p in read_json(Path(doss_dir) / "03_evidence" / "trials.json")}
    cache: dict[str, str] = {}

    def load(trial: str) -> str:
        if trial not in cache:
            cache[trial] = evidence.transcript(root / rels[trial], TRANSCRIPT_CHECK_BUDGET) if rels.get(trial) else ""
        return cache[trial]

    return load


def run_target(ctx: Context, target: dict[str, Any], index: evidence.TrialIndex) -> dict[str, Any]:
    """对一个对象跑完六步，返回写入 target.json 的汇总。"""
    benchmark = ctx.benchmark
    task_id, branch_id = target["task_id"], target.get("branch_id") or None
    name = object_name(target)
    work = ctx.work / "objects" / name
    work.mkdir(parents=True, exist_ok=True)
    summary_path = work / "target.json"
    summary: dict[str, Any] = read_json(summary_path) if summary_path.is_file() else {
        "task_id": task_id, "branch_id": branch_id, "round_id": ctx.round_id, "prescriptions": []}
    solver = ctx.solver or latest_model(index, task_id)
    summary.update(task_id=task_id, branch_id=branch_id, solver=solver)
    summary.pop("error", None)
    summary.pop("paused", None)

    # 1. 卷宗。
    index_path = work / "dossier" / "INDEX.md"
    if "dossier" in ctx.steps or not index_path.is_file():
        doss = dossier.build(api, benchmark, target, work / "dossier", index, ctx.book, model_filter=solver or None)
        write_json(work / "dossier.json", doss)
    else:
        doss = read_json(work / "dossier.json")
    summary["dossier"] = {k: doss[k] for k in ("trials", "failing", "models")}

    # 2. 诊断。上一次没拿到报告（调用失败）时这一次重做。
    diag_path = work / "diagnose.json"
    has_report = diag_path.is_file() and bool(read_json(diag_path).get("report"))
    if "diagnose" in ctx.steps and (not has_report or "diagnose" in ctx.redo):
        packs = read_json(work / "dossier" / "03_evidence" / "trials.json")
        prompt = prompts.diagnose(index_path=str(index_path), model=solver or "（未知）")
        try:
            report, calls = _ask(ctx, prompt, f"{name}-diagnose", lambda data: parse(GapReport, data))
            citation = verify_citations(report, packs, texts=transcript_loader(benchmark, work / "dossier"))
            diag = {"report": report.model_dump(), "citation": citation, "agent": {"calls": calls}, "packs": len(packs), "error": None}
        except AskFailed as exc:
            diag = {"report": None, "citation": {"verified": 0, "total": 0, "rate": 0.0, "details": []}, "agent": {"calls": exc.calls},
                    "packs": len(packs), "error": str(exc)[:1500]}
        write_json(diag_path, diag)
    else:
        diag = read_json(diag_path) if diag_path.is_file() else {
            "report": None, "citation": {"verified": 0, "total": 0, "rate": 0.0, "details": []}, "agent": {"calls": []}, "error": "没有诊断结果"}
    summary["diagnosis"] = _diagnosis_summary(diag)
    write_json(summary_path, summary)

    # 3. 开方：诊断有报告就开（没有缺口时开"探边界"的处方），诊断本身失败时跳过；上一次开方失败时这一次重做。
    rx_path = work / "prescriptions.json"
    rx_done = rx_path.is_file() and not read_json(rx_path).get("error") if rx_path.is_file() else False
    if "propose" in ctx.steps and (not rx_done or "propose" in ctx.redo) and diag.get("report"):
        citation = diag["citation"]
        notes = "引用核对：" + (f"{citation['verified']}/{citation['total']} 处引用核实。" if citation.get("total") else "报告里没有任何证据引用。")
        bad = [d for d in citation.get("details") or [] if not d.get("ok")]
        if bad:
            notes += " 以下引用对不上，开方时不要依赖它们：" + "；".join(f"{d['trial']}（{d['note'][:200]}）" for d in bad[:6])
        prompt = prompts.propose(index_path=str(index_path), model=solver or "（未知）", report=diag["report"], citation_notes=notes,
                                 max_rx=ctx.max_rx, on_branch=bool(branch_id), min_new=ctx.min_new,
                                 has_gaps=bool((diag["report"].get("gaps") or [])))
        try:
            rxset, calls = _ask(ctx, prompt, f"{name}-propose", lambda data: parse(PrescriptionSet, data))
            items = rxset.resolve()[:ctx.max_rx]
            data = {"task_id": task_id, "branch_id": branch_id, "prescriptions": [r.model_dump() for r in items], "notes": "", "agent": {"calls": calls}}
        except AskFailed as exc:
            data = {"task_id": task_id, "branch_id": branch_id, "prescriptions": [], "agent": {"calls": exc.calls}, "error": str(exc)[:1500]}
        write_json(rx_path, data)
    elif not rx_path.is_file():
        write_json(rx_path, {"task_id": task_id, "branch_id": branch_id, "prescriptions": [], "note": "没有诊断结果，未开方"})
    rxdata = read_json(rx_path)
    summary["proposals"] = {"count": len(rxdata.get("prescriptions") or []), "agent": _tokens_minutes((rxdata.get("agent") or {}).get("calls") or []),
                            "error": rxdata.get("error")}
    write_json(summary_path, summary)

    # 4~6. 每条处方：构建、测试、结算（--steps 里给了 build 或 test 就进这一段）。
    if {"build", "test"} & ctx.steps:
        summary["prescriptions"] = _run_prescriptions(ctx, target, work, rxdata, index, solver, summary_path, summary)
    summary["done"] = True
    write_json(summary_path, summary)
    return summary


def _run_prescriptions(ctx: Context, target: dict[str, Any], work: Path, rxdata: dict[str, Any], index: evidence.TrialIndex, solver: str,
                       summary_path: Path, summary: dict[str, Any]) -> list[dict[str, Any]]:
    """逐条处方做构建、测试、结算；每做完一条就把 target.json 重写一遍。返回全部处方的条目。

    已经做完的处方跳过（--redo 里有 build 或 test 时重做）；中途暂停时把已完成的条目落盘后再抛 SchedulePaused。
    """
    task_id = target["task_id"]
    redo = bool({"build", "test"} & ctx.redo)
    kept: list[dict[str, Any]] = []
    for raw in rxdata.get("prescriptions") or []:
        rx = parse(Prescription, raw)
        rx.task_id = rx.task_id or task_id
        previous = next((p for p in summary.get("prescriptions", []) if p.get("name") == rx.name), None)
        if previous and previous.get("done") and not redo:
            kept.append(previous)
            continue
        try:
            kept.append(_run_prescription(ctx, target, work, rx, index, solver))
        except SchedulePaused:
            summary["prescriptions"], summary["paused"] = kept, True
            write_json(summary_path, summary)
            raise
        summary["prescriptions"] = kept
        write_json(summary_path, summary)
    return kept


def _run_prescription(ctx: Context, target: dict[str, Any], work: Path, rx: Prescription, index: evidence.TrialIndex, solver: str) -> dict[str, Any]:
    """一条处方的构建、测试、结算；返回写进 target.json 的那一项。"""
    benchmark, name = ctx.benchmark, object_name(target)
    rx_dir = work / rx.name
    rx_dir.mkdir(parents=True, exist_ok=True)
    entry: dict[str, Any] = {"name": rx.name, "kind": rx.kind, "layer": rx.layer, "mechanism": rx.mechanism, "p_hit": rx.p_hit,
                             "targets_gap": rx.targets_gap[:300], "expected": rx.expected.model_dump(), "build_calls": [], "done": False}
    csv_path = evidence.evolution_root(REPO_ROOT, benchmark) / "discovery_cost.csv"

    # 假设账本：同一条处方重跑时接着用原来那条假设，不重复登记。
    with ctx.book.transaction() as book:
        hyp = next((h for h in book.hypotheses if h.get("round") == ctx.round_id and h.get("prescription") == rx.name), None)
        if hyp is None:
            hyp = book.add_hypothesis({"task_id": rx.task_id, "round": ctx.round_id, "prescription": rx.name, "kind": rx.kind, "layer": rx.layer,
                                       "parent_branch_id": rx.parent_branch_id, "params": rx.params, "mechanism": rx.mechanism,
                                       "expected": rx.expected.model_dump(), "p_hit": rx.p_hit})
    entry["hyp_id"] = hyp["hyp_id"]

    def builder(staging: Path, prescription: Prescription, feedback: str) -> dict[str, Any]:
        """构建阶段的 Agent 调用：在草稿里实现处方，返回它自报的改动；产出不是 JSON 对象时抛 ValueError，进修补轮。"""
        common = {"staging": str(staging), "dossier": str(work / "dossier"), "rx": prescription.model_dump()}
        text = prompts.repair(feedback=feedback, **common) if feedback else prompts.build(**common)
        outcome = _call(ctx, "evaluator-builder", text, label=f"{name}-{prescription.name}-build", timeout_sec=BUILD_TIMEOUT_SEC)
        entry.setdefault("build_calls", []).append(_call_record(outcome))
        if not isinstance(outcome["json"], dict):
            raise ValueError(f"构建 Agent 没有输出 JSON 对象（ok={outcome['ok']}，timed_out={outcome['timed_out']}）")
        return outcome["json"]

    # 4. 构建。
    build_path = rx_dir / "build.json"
    if "build" in ctx.redo or not (build_path.is_file() and read_json(build_path).get("ok")):
        built = build.build(api, benchmark, rx, rx_dir, ctx.staging_root, builder=builder, repair_rounds=ctx.repair_rounds)
    else:
        built = read_json(build_path)
        entry["build_calls"] = _recovered_build_calls(ctx, name, rx.name)
    entry.update(built_ok=built["ok"], branch_id=built["branch_id"], selection=built.get("selection"),
                 rounds=built["authoring"]["rounds"], changed_files=built["authoring"]["changed_files"],
                 failed_gates=[g["gate"] for g in built["gate_log"] if not g["ok"]][-4:], error=(built["errors"] or [""])[-1][:1200])
    if not built["ok"]:
        if not (rx_dir / "settle.json").is_file():
            with ctx.book.transaction() as book:
                result = settle.judge([], rx, built, book, solver)
                settle.apply(result, [], rx, built, book, round_id=ctx.round_id, hyp_id=hyp["hyp_id"], model=solver, reason=entry["error"])
            settle.save(result, rx_dir)
            settle.write_row(csv_path, result, rx, built, round_id=ctx.round_id, evaluator=_tokens_minutes(entry["build_calls"]))
        entry.update(done=True, info_type="gate_rejected")
        return entry
    if "test" not in ctx.steps:
        # 只构建不测试：留着 build.json，下次带着 test 步骤重跑时直接用它。
        entry.update(done=False)
        return entry

    # 5. 测试：对照臂优先用处方自带的，其次是父分支，最后是原题对照分支。
    control = built["control_branch_id"] or rx.parent_branch_id or build.ensure_base_branch(api, benchmark, rx.task_id)
    entry["control_branch_id"] = control
    # --redo test：把上一次的试次和结算挪进 history/，重新跑、重新记账。
    if "test" in ctx.redo and (rx_dir / "test").exists():
        archive = rx_dir / "history" / new_id("test")
        archive.mkdir(parents=True)
        (rx_dir / "test").rename(archive / "trials")
        if (rx_dir / "settle.json").is_file():
            (rx_dir / "settle.json").rename(archive / "settle.json")
        with ctx.book.transaction() as book:
            for item in book.hypotheses:
                if item.get("hyp_id") == hyp["hyp_id"]:
                    item.update(status="open", note="重测")
    rows = testrun.schedule(benchmark, control, built["branch_id"], ctx.k, rx_dir / "test", index,
                            max_wait_sec=ctx.max_wait_sec, lock_wait_sec=ctx.lock_wait_sec, outage_wait_sec=ctx.outage_wait_sec)
    if any(r.get("timed_out") and not r.get("finished") for r in rows):
        raise SchedulePaused(f"{rx.name}：有试次超过等待上限仍在运行，下次重跑会接着等，见 {rx_dir / 'test' / 'trials.json'}")

    # 5b. 行为复核：让评估 Agent 读两臂的全部轨迹，报告稳定的行为差异（引文逐条核对）；得分相同不代表行为相同。
    review = None
    review_path = rx_dir / "review.json"
    if "review" in ctx.steps:
        if review_path.is_file() and "review" not in ctx.redo:
            review = read_json(review_path)
        else:
            review = _review_behavior(ctx, name, rx, rx_dir / "test", rows, solver)
            write_json(review_path, review)
        entry["review_calls"] = (review.get("agent") or {}).get("calls") or []

    # 6. 结算：已经结算过（上次在落盘汇总前中断）就只重读结果，不重复记账。
    rows = testrun.with_behavior(rx_dir / "test", rows)
    seen = sorted({r["model"] for r in rows if r.get("model")})
    model = seen[0] if seen else solver
    settle_path = rx_dir / "settle.json"
    if settle_path.is_file() and hyp.get("status") != "open":
        result = read_json(settle_path)
    else:
        with ctx.book.transaction() as book:
            result = settle.judge(rows, rx, built, book, model, review=review)
            result["models_seen"] = seen
            if seen and solver and not any(solver in m or m in solver for m in seen):
                result["warning"] = f"试次记录的模型是 {seen}，不是预期的 {solver}：对照与难臂的比较只在同模型下成立，请核对评测的运行配置"
            settle.apply(result, rows, rx, built, book, round_id=ctx.round_id, hyp_id=hyp["hyp_id"], model=model)
        settle.save(result, rx_dir)
        settle.write_row(csv_path, result, rx, built, round_id=ctx.round_id, evaluator=_tokens_minutes(entry["build_calls"]))
    entry.update(done=True, info_type=result["info_type"], verified=result["verified"], informative=bool(result.get("informative")),
                 new_dimension=result["new_dimension"],
                 gap_id=result.get("gap_id"), behavior_gap_id=result.get("behavior_gap_id"),
                 behavior_shift=[s["feature"] for s in result.get("behavior_shift") or []],
                 behavior_review=[s["feature"] for s in result.get("behavior_review") or []],
                 control=result["control"], variant=result["variant"], delta=result["delta"],
                 pairs=result["pairs"], drop_rounds=result["drop_rounds"], failed_checks=result["signature"]["failed_checks"][:8],
                 cost=result["cost"], warning=result.get("warning"))
    return entry


def _diagnosis_summary(diag: dict[str, Any]) -> dict[str, Any]:
    """把 diagnose.json 压成 target.json 里的 diagnosis 一节。"""
    return {"gaps": len((diag.get("report") or {}).get("gaps") or []),
            "citation": {k: diag["citation"].get(k) for k in ("verified", "total", "rate")},
            "rate_ok": bool(diag["citation"].get("total")) and diag["citation"]["rate"] >= DIAGNOSIS_RATE,
            "agent": _tokens_minutes((diag.get("agent") or {}).get("calls") or []), "error": diag.get("error")}


def reverify(ctx: Context) -> dict[str, Any]:
    """不调模型：用当前的核对规则，把一轮里已有的诊断报告重新核对一遍，更新 diagnose.json、target.json 和 round.json。

    核对规则改了之后用它重算可核实率；返回 {对象名: 新的核对结果}。
    """
    path = ctx.work / "round.json"
    report = read_json(path) if path.is_file() else {"objects": []}
    out: dict[str, Any] = {}
    for item in report.get("objects", []):
        work = ctx.work / "objects" / object_name(item)
        diag_path = work / "diagnose.json"
        if not diag_path.is_file():
            continue
        diag = read_json(diag_path)
        if not diag.get("report"):
            continue
        packs = read_json(work / "dossier" / "03_evidence" / "trials.json")
        diag["citation"] = verify_citations(parse(GapReport, diag["report"]), packs, texts=transcript_loader(ctx.benchmark, work / "dossier"))
        write_json(diag_path, diag)
        out[object_name(item)] = diag["citation"]
        summary_path = work / "target.json"
        if summary_path.is_file():
            summary = read_json(summary_path)
            summary["diagnosis"] = _diagnosis_summary(diag)
            write_json(summary_path, summary)
            item["diagnosis"] = summary["diagnosis"]
    report["thresholds"] = thresholds(report.get("objects", []))
    write_json(path, report)
    return out


def thresholds(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """评两条及格线，返回 {diagnosis: {verified, total, rate, ok}, build: {built, total, rate, ok, coded_built, coded_total, coded_rounds}, ok}。

    例：三个对象合计 12 处引用核实 10 处，6 条处方建成 4 条（其中要写新代码的 3 条建成 2 条），返回
        {'diagnosis': {'verified': 10, 'total': 12, 'rate': 0.8333, 'ok': True}, 'build': {'built': 4, 'total': 6, 'rate': 0.6667, 'ok': True, …}, 'ok': True}。
    """
    verified = sum((s.get("diagnosis") or {}).get("citation", {}).get("verified", 0) for s in summaries)
    total = sum((s.get("diagnosis") or {}).get("citation", {}).get("total", 0) for s in summaries)
    items = [p for s in summaries for p in s.get("prescriptions", []) if p.get("done")]
    coded = [p for p in items if p.get("kind") in ("new_option", "new_dimension")]
    built = sum(1 for p in items if p.get("built_ok"))
    coded_built = sum(1 for p in coded if p.get("built_ok"))
    diagnosis = {"verified": verified, "total": total, "rate": round(verified / total, 4) if total else 0.0}
    diagnosis["ok"] = bool(total) and diagnosis["rate"] >= DIAGNOSIS_RATE
    construction = {"built": built, "total": len(items), "rate": round(built / len(items), 4) if items else 0.0,
                    "coded_built": coded_built, "coded_total": len(coded), "coded_rounds": sorted(p.get("rounds", 0) for p in coded if p.get("built_ok"))}
    construction["ok"] = bool(items) and construction["rate"] >= BUILD_RATE
    return {"diagnosis": diagnosis, "build": construction, "ok": diagnosis["ok"] and construction["ok"]}


def _totals(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """全轮合计：各信息类型的处方数、新维度数、新增缺口数、试次数、用时与成本（评估 Agent 与被测试次分开记）。"""
    items = [p for s in summaries for p in s.get("prescriptions", []) if p.get("done")]
    counts: dict[str, int] = {}
    for item in items:
        counts[item.get("info_type") or "?"] = counts.get(item.get("info_type") or "?", 0) + 1
    costs = [p["cost"]["cost_usd"] for p in items if isinstance((p.get("cost") or {}).get("cost_usd"), (int, float))]
    agent_minutes = 0.0
    agent_tokens = 0
    for s in summaries:
        for key in ("diagnosis", "proposals"):
            agent_minutes += float(((s.get(key) or {}).get("agent") or {}).get("minutes") or 0)
            agent_tokens += sum(int(v) for v in (((s.get(key) or {}).get("agent") or {}).get("tokens") or {}).values())
        for p in s.get("prescriptions", []):
            for call in (p.get("build_calls") or []) + (p.get("review_calls") or []):
                agent_minutes += float(call.get("duration_sec") or 0) / 60
                agent_tokens += sum(int(v) for v in (call.get("tokens") or {}).values())
    return {"prescriptions": len(items), "info_types": counts, "new_dimensions": sum(1 for p in items if p.get("new_dimension")),
            "gaps_added": sum(1 for p in items if p.get("gap_id")),
            "behavior_observations": sum(1 for p in items if p.get("behavior_gap_id")),
            "informative": sum(1 for p in items if p.get("informative") is not False and (p.get("informative") or p.get("info_type") in CONCLUSIVE)),
            "trials": sum((p.get("cost") or {}).get("trials", 0) for p in items),
            "trial_minutes": round(sum((p.get("cost") or {}).get("minutes", 0) for p in items), 1),
            "trial_cost_usd": round(sum(costs), 4) if costs else None,
            "evaluator_minutes": round(agent_minutes, 1), "evaluator_tokens": agent_tokens}


def run_round(ctx: Context, targets: list[dict[str, Any]]) -> dict[str, Any]:
    """跑完整轮：逐个对象处理，每处理完一个就把 round.json 重写一遍；返回 round.json 的内容。

    一个对象出错或暂停只影响它自己：错误记进 round.json 后接着处理下一个对象。
    """
    branch_ids = {b["branch_id"] for t in targets for b in api.list_branches(ctx.benchmark, t["task_id"])}
    index = build_index(ctx.benchmark, targets)
    path = ctx.work / "round.json"
    report: dict[str, Any] = {"round_id": ctx.round_id, "benchmark": ctx.benchmark, "evaluator_model": ctx.runner.channel["model"],
                              "evaluator_channel": ctx.runner.channel["key"], "k": ctx.k, "max_rx": ctx.max_rx, "solver": ctx.solver or None,
                              "index_rows": len(index.rows), "objects": []}
    for target in targets:
        name = object_name(target)
        try:
            summary = run_target(ctx, target, index)
        except SchedulePaused as exc:
            summary = read_json(ctx.work / "objects" / name / "target.json")
            summary.update(paused=True, error=str(exc)[:800], done=False)
        except Exception as exc:  # 驱动程序自己的错也要记下来，不能让整轮停在一个对象上
            summary = {"task_id": target["task_id"], "branch_id": target.get("branch_id"), "error": f"{type(exc).__name__}: {exc}"[:1500],
                       "diagnosis": {"citation": {"verified": 0, "total": 0, "rate": 0.0}}, "prescriptions": []}
        report["objects"] = [o for o in report["objects"] if object_name(o) != name] + [summary]
        report["thresholds"] = thresholds(report["objects"])
        report["totals"] = _totals(report["objects"])
        write_json(path, report)
    return report


def _review_behavior(ctx: Context, name: str, rx: Prescription, test_dir: Path, rows: list[dict[str, Any]], solver: str) -> dict[str, Any]:
    """行为复核：给评估 Agent 备一份两臂全部有效试次的卷宗（判分、行为、轨迹），让它报告稳定的行为差异，并核对引文。

    返回 {shifts, notes, agent} 或 {shifts: [], error, agent}；shifts 的每一项带 verified（引文在轨迹里找得到、并且两臂都点了名）。
    复核卷宗在 <处方目录>/test/review/ 下：INDEX.md 加每个试次一个文件（文件名是 <角色>-<轮次>.md）。
    """
    doss = Path(test_dir) / "review"
    if doss.exists():
        shutil.rmtree(doss)
    doss.mkdir(parents=True)
    root = evidence.output_root(REPO_ROOT, ctx.benchmark)
    lines = ["# 行为复核索引", "", f"对象：{name}　处方：{rx.name}　被测模型：{solver or '（未知）'}", "",
             "文件搜索工具看不到这个目录，请按下面的路径逐个读取。", ""]
    rels: dict[str, str] = {}
    for row in rows:
        if not row.get("trial") or not row.get("clean") or not row.get("pack"):
            continue
        pack = read_json(Path(test_dir) / str(row["pack"]))
        text = dossier._trial_markdown(pack, full=True).replace("# 试次 ", f"# [{row['role']}] 第 {row['round']} 轮　试次 ", 1)
        text += "\n## 轨迹\n\n" + evidence.transcript(root / pack["rel"], dossier.TRANSCRIPT_BUDGET)
        write_text(doss / f"{row['role']}-{row['round']}.md", text)
        rels[pack["trial"]] = pack["rel"]
        lines.append(f"- {row['role']}-{row['round']}.md　[{row['role']}] 第 {row['round']} 轮　得分 {row.get('reward')}　"
                     f"未通过 {len(row.get('failed_checks') or [])} 项")
    lines += ["", "control 是对照臂（父环境），variant 是难臂（新环境）。"]
    write_text(doss / "INDEX.md", "\n".join(lines) + "\n")

    def load(trial: str) -> str:
        rel = rels.get(trial)
        return evidence.transcript(root / rel, TRANSCRIPT_CHECK_BUDGET) if rel else ""

    prompt = prompts.review(index_path=str(doss / "INDEX.md"), model=solver or "（未知）", rx_name=rx.name, expectation=rx.expected.effect)
    try:
        report, calls = _ask(ctx, prompt, f"{name}-{rx.name}-review", lambda data: parse(BehaviorReport, data))
    except AskFailed as exc:
        return {"shifts": [], "error": str(exc)[:800], "agent": {"calls": exc.calls}}
    return {"shifts": verify_behavior_report(report, load), "notes": report.notes, "agent": {"calls": calls}}


def _recovered_build_calls(ctx: Context, name: str, rx_name: str) -> list[dict[str, Any]]:
    """沿用已有构建结果时，从落盘的事件流里把构建阶段的几次调用补记回来（token 与工具调用数；用时已无从得知，记 0）。

    事件流文件名是 <对象名>-<处方名>-build-<运行编号>.jsonl。
    """
    calls = []
    for path in sorted((ctx.work / "agent").glob(f"{name}-{rx_name}-build-*.jsonl")):
        parsed = agent.Runner._parse(path)
        calls.append({"ok": True, "timed_out": False, "duration_sec": 0, "tokens": parsed["tokens"],
                      "cost_usd": price(parsed["tokens"], ctx.runner.channel["model"]), "tool_calls": len(parsed["tool_calls"]),
                      "log": str(path), "model": ctx.runner.channel["model"], "channel": ctx.runner.channel["key"], "recovered": True})
    return calls


def reset_prescription(ctx: Context, target_name: str, rx_name: str, keep_artifacts: bool = False) -> dict[str, Any]:
    """把一条处方的全部产物挪进 history/，并清掉它在三本账和发现表里的记录；之后重跑会把这条处方当成新的。

    用在驱动程序自己出错的时候（例：门禁逻辑有 bug 误拒了一条处方，或结算规则改了）：处方本身没错，不该让它在账上留一条错误结论。
    keep_artifacts 为真时保留处方目录（构建结果和试次都还在），只把 settle.json 挪走：重跑时会沿用构建、不重跑已完成的试次，只重新结算。
    正在后台跑的试次不受影响，它跑完后只是没人去读。
    例：reset_prescription(ctx, '<题号>', 'explicit-contract') 返回 {'archived': <history 目录>, 'hypotheses': 1, 'gaps': 1, 'outcomes': 1, 'csv_rows': 1}。
    """
    work = ctx.work / "objects" / target_name
    rx_dir = work / rx_name
    summary_path = work / "target.json"
    summary = read_json(summary_path) if summary_path.is_file() else {"prescriptions": []}
    removed = [p for p in summary.get("prescriptions", []) if p.get("name") == rx_name]
    archived = None
    if rx_dir.exists():
        if keep_artifacts:
            if (rx_dir / "settle.json").is_file():
                archived = work / "history" / new_id("settle")
                archived.mkdir(parents=True)
                (rx_dir / "settle.json").rename(archived / "settle.json")
        else:
            archived = work / "history" / new_id("rx")
            archived.mkdir(parents=True)
            rx_dir.rename(archived / "prescription")
    summary["prescriptions"] = [p for p in summary.get("prescriptions", []) if p.get("name") != rx_name]
    summary["done"] = False
    write_json(summary_path, summary)

    hyp_ids = {h.get("hyp_id") for h in removed if h.get("hyp_id")}
    branches = {p.get("branch_id") for p in removed} | {p.get("control_branch_id") for p in removed}
    task_id = summary.get("task_id")
    counts = {"hypotheses": 0, "gaps": 0, "outcomes": 0}
    with ctx.book.transaction() as book:
        mine = [h for h in book.hypotheses if h.get("round") == ctx.round_id and h.get("prescription") == rx_name]
        hyp_ids |= {h.get("hyp_id") for h in mine}
        book.hypotheses = [h for h in book.hypotheses if h.get("hyp_id") not in hyp_ids]
        counts["hypotheses"] = len(mine)
        gaps = book.gaps
        book.gaps = [g for g in gaps if g.get("gap_id") not in {p.get("gap_id") for p in removed if p.get("gap_id")}
                     and g.get("hyp_id") not in hyp_ids]
        counts["gaps"] = len(gaps) - len(book.gaps)
        for item in book.experience:
            outcomes = item.get("outcomes") or []
            def mine_outcome(o: dict[str, Any]) -> bool:
                return (o.get("round") == ctx.round_id and o.get("task_id") == task_id
                        and (o.get("prescription") == rx_name or (not o.get("prescription") and o.get("branch_id") in branches)))
            kept = [o for o in outcomes if not mine_outcome(o)]
            if len(kept) != len(outcomes):
                counts["outcomes"] += len(outcomes) - len(kept)
                item["outcomes"] = kept
                item["stats"] = {"tried": len(kept), "verified_drop": sum(1 for o in kept if o.get("verified")),
                                 "deltas": [o["delta"] for o in kept if isinstance(o.get("delta"), (int, float))]}
    csv_path = evidence.evolution_root(REPO_ROOT, ctx.benchmark) / "discovery_cost.csv"
    rows = 0
    if csv_path.is_file():
        lines = [line for line in csv_path.read_text(encoding="utf-8").splitlines()
                 if not (line.split(",")[0:1] == [ctx.round_id] and len(line.split(",")) > 1 and line.split(",")[2] == rx_name)]
        rows = sum(1 for _ in csv_path.open(encoding="utf-8")) - len(lines)
        csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path = ctx.work / "round.json"
    if path.is_file():
        report = read_json(path)
        for item in report.get("objects", []):
            if object_name(item) == target_name:
                item["prescriptions"] = [p for p in item.get("prescriptions", []) if p.get("name") != rx_name]
        report["thresholds"] = thresholds(report.get("objects", []))
        report["totals"] = _totals(report.get("objects", []))
        write_json(path, report)
    return {"archived": str(archived) if archived else None, "removed_entries": len(removed), "csv_rows": rows, **counts}


def stage_report(paths: list[Path]) -> dict[str, Any]:
    """把几轮的 round.json 合成一份阶段汇总：各对象带上轮次号放在一起，两条及格线与合计按全部对象重算。

    一个阶段的对象可能分在几轮里跑（例：code 与 web 两个分集各开一轮，好并行），评及格线时要把它们合起来看。
    """
    rounds, objects = [], []
    for path in paths:
        report = read_json(Path(path))
        rounds.append({k: report.get(k) for k in ("round_id", "evaluator_model", "evaluator_channel", "k", "max_rx")})
        objects.extend({**item, "round_id": report.get("round_id")} for item in report.get("objects", []))
    return {"rounds": rounds, "thresholds": thresholds(objects), "totals": _totals(objects), "objects": objects}


def new_round_id() -> str:
    """新的轮次号，例：ev-20261220T093000-1a2b3c4d。"""
    return new_id("ev")
