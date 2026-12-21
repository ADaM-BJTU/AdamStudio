"""协同进化全自动闭环编排器：自动串联"诊断开方 → 单层校验 → 物化与双测验收 → r1 初筛 → 硬噪声剥离 → k 轮复核入库"。

本模块不修改任何已有的适配器或界面文件，只通过 env_interface.registry.api 驱动任意已注册评测；
运行过程中落盘的分支（branch.json / acceptance.json）、试次（result.json）和轮次账本会由 monitor/ 观测台每 15 秒自动捕获展示。

单轮（run_evolution_round）的六个自动化阶段与熔断规则：
1. 选题与去重：扫描题目清单与既有分支，排除已物化过的 (task_id, params) 组合，定位同题 Clean Base 历史基线分；
2. 方案生成（三种模式）：
   - --plan <yaml/json>：直接按给定方案文件执行；
   - --planner llm：把题包维度声明、已有分支与目标拼成提示词交给 opencode run（Evaluator Agent），要求只改单一环境层；
   - --planner grid：不调模型，按题包 manifest 自动枚举尚未跑过的单环境层参数变体（适合批量无人值守扫盲或干跑演练）；
3. 单层门禁：经 api.compose 校验参数合法性，并强制要求实际修改的环境层数 == 1（跨层混改直接拦截）；
4. 双测验收门禁：经 api.materialize 原子物化分支后立即执行 api.acceptance，要求 passed=True 且不得出现反例漏判；
   验收不过的分支默认自动清理删除（避免脏分支堆积在 branches/），记入轮次淘汰漏斗；
5. r1 初筛与噪声剥离：提交首轮评测并轮询至终态，若命中基础设施瞬时噪声（超时/限流/拉镜像中断）按 --max-noise-retries 自动重跑，
   仍含硬噪声的试次归入 noisy_stripped，绝不计为有效掉分；
6. k 轮复核入库与熔断：仅对"r1 零异常无噪且得分低于 Clean Base"的候选分支自动补跑至 --verify-k 轮（默认 k=3），
   计算均分、配对降幅、保留率与 Pass^k；单轮硬噪声比例超过 --max-noise-rate（默认 15%，且总试次 >= 4）时触发熔断停止后续轮次。

磁盘产物布局（位于 benchmarks/<评测>/output/evolution/<round_id>/）：

    output/evolution/evolve-20261219T110500-a1b2c3d4/
    ├── round_report.json         实时更新的漏斗计数、每个分支的阶段状态、六维指标与熔断原因
    └── verified_branches.json    本轮通过 k 次无噪复核确认的真实困难分支清单（可直接喂给下一阶段 SFT/RL）
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Any

from .editor import load_variants
from .propose import invoke_opencode
from .protocol import InterfaceError
from .registry import REPO_ROOT, api
from .spec.schema import TaskSpec, VariantSpec
from tools.records import new_id, read_json, write_json

# 评测子进程进入这些状态之一即视为当次运行已结束。
TERMINAL_RUN_STATES = frozenset({"completed", "error", "planned", "cancelled", "failed"})

# 可自动重跑一次的瞬时基础设施故障特征（非题目本身死局）。
TRANSIENT_NOISE_CODES = frozenset({"registry_eof", "image_short_read", "connection_reset", "rate_limit", "proxy_error"})

EVALUATOR_SINGLE_LAYER_PROMPT = """你是协同进化闭环中的 Evaluator Agent。请根据以下任务包的维度清单与历史基线情况，开出下一批环境编辑处方。

## 硬性工程铁律（违反任意一条将被门禁直接拦截）
1. 单分支只改一个环境层：每条方案的 params 相对 defaults 只能修改同一个 layer（initial_state / interaction / feedback / agent 之一）下的维度，严禁跨层混改。
2. 严禁重复已有分支：不得输出与 context 中 existing_param_sets 相同的参数组合。
3. 严守清单约束：所有维度名与取值必须严格来自 manifest.parameters，且满足 requires 与 conflicts 约束。
4. 保持可解与防背题：对基线已高分通过的题目，优先选择能检验真实泛化或暴露边界盲区的单维变更。

## 补充演化目标
{{goal}}

## 上一次门禁拦截反馈
{{error_feedback}}

## 输出格式
请只输出一个合法 JSON 数组（最多 {{max_branches}} 条，不要输出额外解释）：
[
  {"task_id": "<题号>", "name": "<简短变体后缀>", "params": {"<维度名>": "<新取值>"}, "reason": "<靶向的能力缺口与预期掉分假设>"}
]

## 候选任务清单与历史上下文
{{context}}
"""


def _params_signature(spec: TaskSpec, params: dict[str, Any]) -> str:
    """将参数补齐默认值后序列化为稳定键序 JSON 字符串，用于判断两个分支的参数实质是否完全相同。

    例：_params_signature(spec, {}) == _params_signature(spec, dict(spec.defaults))。
    """
    try:
        normalized = spec.normalize(params)
    except ValueError:
        normalized = {**spec.defaults, **(params or {})}
    return json.dumps(normalized, sort_keys=True, ensure_ascii=False)


def _check_dual_acceptance(report: dict[str, Any]) -> tuple[bool, str]:
    """核对 api.acceptance 返回的验收报告是否满足正反例门禁，返回 (是否通过, 原因摘要)。

    要求顶层 passed 为 True，且所有未跳过的正例（oracle/reference）与反例（start_state_not_passed）子检查均为 True。
    """
    if not isinstance(report, dict) or not report.get("passed"):
        return False, "顶层 acceptance.passed 不为 True"
    checks = [c for c in (report.get("checks") or []) if isinstance(c, dict) and not c.get("skipped")]
    failed_names = [str(c.get("name")) for c in checks if not c.get("passed")]
    if failed_names:
        return False, f"未通过验收子项：{', '.join(failed_names)}"
    return True, "验收通过"


def _inspect_completed_run(repo_root: Path, benchmark: str, run_record: dict[str, Any]) -> dict[str, Any]:
    """从结束后的运行记录（及其试次目录）提取分数、硬噪声码与 Token/工具调用统计。

    兼容两类适配器返回形状：
    - run_record 自身带 results 列表（如 Terminal-Bench）；
    - run_record 顶层带 reward / error，并在 path/native/ 下落盘 Harbor 试次目录（如 WorkBuddy）。
    """
    status = str(run_record.get("status") or "")
    if status == "planned":
        return {"is_clean": True, "is_dry_run": True, "reward": None, "hard_noise": [], "tokens": 0, "tool_calls": 0}

    hard_noise: list[str] = []
    err_text = str(run_record.get("error") or "").lower()

    reward: float | None = None
    tokens = 0
    tool_calls = 0

    results_list = run_record.get("results")
    if isinstance(results_list, list) and results_list:
        first = results_list[0] if isinstance(results_list[0], dict) else {}
        if isinstance(first.get("reward"), (int, float)) and math.isfinite(first["reward"]):
            reward = float(first["reward"])
        if first.get("error"):
            err_text = f"{err_text}\n{str(first['error']).lower()}"
        tokens = int((first.get("input_tokens") or 0) + (first.get("output_tokens") or 0))
        tool_calls = int(first.get("tool_calls") or 0)
    elif isinstance(run_record.get("reward"), (int, float)) and math.isfinite(run_record["reward"]):
        reward = float(run_record["reward"])

    # 若运行目录落盘了原生试次目录，进一步检查 50k 截断、Playwright 启动、Python 约束等细粒度噪声。
    run_path_str = run_record.get("path")
    if isinstance(run_path_str, str) and run_path_str:
        run_dir = Path(run_path_str)
        if run_dir.is_dir():
            for res_file in sorted(run_dir.rglob("result.json")):
                tdir = res_file.parent
                if tdir == run_dir or not ((tdir / "agent").is_dir() or (tdir / "verifier").is_dir()):
                    continue
                try:
                    tdoc = read_json(res_file)
                except Exception:
                    continue
                if reward is None:
                    robj = (tdoc.get("verifier_result") or {}).get("rewards") or tdoc.get("rewards") or {}
                    if isinstance(robj.get("reward"), (int, float)):
                        reward = float(robj["reward"])
                ar = tdoc.get("agent_result") or {}
                if not tokens:
                    tokens = int((ar.get("n_input_tokens") or 0) + (ar.get("n_cache_tokens") or 0) + (ar.get("n_output_tokens") or 0))
                exc = tdoc.get("exception_info") or tdoc.get("error") or tdoc.get("verifier_error")
                if exc:
                    err_text = f"{err_text}\n{str(exc).lower()}"
                max_out = (((tdoc.get("config") or {}).get("agent") or {}).get("kwargs") or {}).get("model_params", {}).get("max_output_tokens")
                out_tok = int(ar.get("n_output_tokens") or 0)
                if (reward is None or reward < 1.0) and isinstance(max_out, (int, float)) and max_out <= 65536 and out_tok >= int(max_out * 0.98):
                    if "output truncated" in err_text or "max_tokens" in err_text:
                        hard_noise.append("truncation_50k")
                break

    if "browsertype.launch" in err_text or "playwright._impl._errors" in err_text:
        hard_noise.append("playwright_boot")
    if "requires-python" in err_text or "no module named pytest" in err_text:
        hard_noise.append("python_runtime_constraint")
    if "429" in err_text and any(k in err_text for k in ("rate", "quota", "limit", "too many")):
        hard_noise.append("rate_limit")
    if ("docker.io" in err_text or "manifest" in err_text) and "eof" in err_text:
        hard_noise.append("registry_eof")
    if "econnreset" in err_text or "connection reset by peer" in err_text:
        hard_noise.append("connection_reset")
    if "timed out" in err_text or "timeout" in err_text:
        hard_noise.append("timeout")
    if "50000" in err_text and "truncat" in err_text and "truncation_50k" not in hard_noise:
        hard_noise.append("truncation_50k")

    if (status == "error" or err_text.strip() or reward is None) and not hard_noise:
        hard_noise.append("execution_exception")

    return {
        "is_clean": len(hard_noise) == 0 and reward is not None,
        "is_dry_run": False,
        "reward": reward,
        "hard_noise": hard_noise,
        "tokens": tokens,
        "tool_calls": tool_calls,
    }


def _collect_existing_context(repo_root: Path, benchmark: str) -> tuple[dict[str, TaskSpec], dict[str, set[str]], dict[str, float]]:
    """收集指定评测的全部 TaskSpec、已物化过的参数签名集合，以及每道题已知的 Clean Base 平均分。"""
    specs: dict[str, TaskSpec] = {}
    seen_params: dict[str, set[str]] = {}
    for row in api.list_tasks(benchmark):
        tid = row["task_id"]
        spec = api.spec(benchmark, tid)
        specs[tid] = spec
        # 原题默认参数本身不能作为新困难分支重复生成。
        seen_params[tid] = {_params_signature(spec, spec.defaults)}

    for br in api.list_branches(benchmark):
        tid = br.get("task_id")
        if tid in specs:
            seen_params[tid].add(_params_signature(specs[tid], br.get("params") or {}))

    # 扫描 output/ 下原题试次的历史无异常均分作为快速配对参考（若某题尚无历史基线分则默认按 1.0 参考线初筛，并在报告注明）。
    base_scores_acc: dict[str, list[float]] = {}
    out_dir = repo_root / "benchmarks" / benchmark / "output"
    if out_dir.is_dir():
        for cur, dirs, files in os.walk(out_dir, followlinks=False):
            if "result.json" in files and ("agent" in dirs or "verifier" in dirs):
                p = Path(cur) / "result.json"
                try:
                    doc = read_json(p)
                except Exception:
                    dirs[:] = []
                    continue
                tname = str(doc.get("task_name") or "").split("/")[-1]
                exc = doc.get("exception_info") or doc.get("error") or doc.get("verifier_error")
                robj = (doc.get("verifier_result") or {}).get("rewards") or doc.get("rewards") or {}
                rew = robj.get("reward")
                if tname in specs and not exc and isinstance(rew, (int, float)) and math.isfinite(rew):
                    # 仅当外层路径不含任何已知改动分支目录名时记作原题试次。
                    rel_parts = set(Path(cur).relative_to(out_dir).parts)
                    if not any(part.startswith(f"{tname}-") for part in rel_parts):
                        base_scores_acc.setdefault(tname, []).append(float(rew))
                dirs[:] = []
                continue
            dirs[:] = [
                d
                for d in dirs
                if d
                not in {
                    "agent",
                    "verifier",
                    "artifacts",
                    "trajectory",
                    "trainer",
                    "branches",
                    "environment",
                    "tests",
                    "solution",
                    "dsh-home",
                    "proxy-logs",
                    "node_modules",
                    ".venv",
                    ".git",
                    "__pycache__",
                }
            ]

    base_means = {tid: round(sum(vals) / len(vals), 4) for tid, vals in base_scores_acc.items() if vals}
    return specs, seen_params, base_means


def discover_grid_candidates(
    benchmark: str,
    specs: dict[str, TaskSpec],
    seen_params: dict[str, set[str]],
    *,
    max_branches: int,
    task_filter: set[str] | None = None,
) -> list[VariantSpec]:
    """确定性单层枚举器（--planner grid）：从题包清单中挑选尚未物化过、且只改动单一环境层的合法变体。

    优先挑题包作者声明的单层 preset，不足时再遍历各维度的非默认取值并经 api.compose 预检。
    """
    proposals: list[VariantSpec] = []
    local_seen = {tid: set(sigs) for tid, sigs in seen_params.items()}

    for tid, spec in sorted(specs.items()):
        if task_filter and tid not in task_filter:
            continue
        # 1. 先检查单层预设。
        for preset in spec.presets:
            if len(proposals) >= max_branches:
                return proposals
            sig = _params_signature(spec, preset.params)
            if sig in local_seen[tid]:
                continue
            try:
                composed = api.compose(benchmark, tid, preset.params)
            except (ValueError, InterfaceError):
                continue
            layers = {info["layer"] for info in (composed.get("changes") or {}).values()}
            if len(layers) == 1:
                local_seen[tid].add(sig)
                proposals.append(
                    VariantSpec(
                        task_id=tid,
                        name=f"auto-{preset.id}"[:48],
                        params=dict(preset.params),
                        reason=preset.question or f"自动单层演化预设：{preset.label}",
                    )
                )

        # 2. 再遍历单维度非默认选项。
        for dim in spec.parameters:
            if dim.type != "select":
                continue
            for opt in dim.options:
                if len(proposals) >= max_branches:
                    return proposals
                if opt.value == dim.default:
                    continue
                cand_params = {dim.name: opt.value}
                sig = _params_signature(spec, cand_params)
                if sig in local_seen[tid]:
                    continue
                try:
                    composed = api.compose(benchmark, tid, cand_params)
                except (ValueError, InterfaceError):
                    continue
                layers = {info["layer"] for info in (composed.get("changes") or {}).values()}
                if len(layers) == 1:
                    local_seen[tid].add(sig)
                    short_val = str(opt.value).replace("_", "-")[:32]
                    proposals.append(
                        VariantSpec(
                            task_id=tid,
                            name=f"auto-{short_val}",
                            params=cand_params,
                            reason=opt.description or dim.effect or f"单层压测 {dim.layer}.{dim.name}={opt.value}",
                        )
                    )
    return proposals


def propose_llm_candidates(
    benchmark: str,
    specs: dict[str, TaskSpec],
    seen_params: dict[str, set[str]],
    base_means: dict[str, float],
    *,
    max_branches: int,
    goal: str = "",
    model: str | None = None,
    task_filter: set[str] | None = None,
) -> list[VariantSpec]:
    """Evaluator Agent 模型开方模式（--planner llm）：调用 opencode run 生成单层演化方案，若违规自动带错重试 1 次。"""
    context_items = []
    for tid, spec in sorted(specs.items()):
        if task_filter and tid not in task_filter:
            continue
        # 仅把还有未探索空间的题目喂给模型，节省上下文并提升命中率。
        context_items.append({
            "task_id": tid,
            "base_mean_score": base_means.get(tid),
            "existing_branch_count": max(0, len(seen_params.get(tid, set())) - 1),
            "manifest": spec.to_manifest(),
        })
        if len(context_items) >= max(max_branches * 3, 10):
            break

    def _render(err_fb: str) -> str:
        prompt = EVALUATOR_SINGLE_LAYER_PROMPT
        replacements = {
            "{{goal}}": goal or "单分支只改一层，优先挑选能有效暴露模型能力短板且评分口径干净的变体",
            "{{error_feedback}}": err_fb or "无（首次生成）",
            "{{max_branches}}": str(max_branches),
            "{{context}}": json.dumps(context_items, ensure_ascii=False, indent=2),
        }
        for k, v in replacements.items():
            prompt = prompt.replace(k, v)
        return prompt

    variants = invoke_opencode(_render(""), model=model)[:max_branches]
    errors = _precheck_single_layer_variants(benchmark, specs, seen_params, variants)
    if errors:
        variants = invoke_opencode(_render("; ".join(errors)), model=model)[:max_branches]
    return variants


def _precheck_single_layer_variants(
    benchmark: str,
    specs: dict[str, TaskSpec],
    seen_params: dict[str, set[str]],
    variants: list[VariantSpec],
) -> list[str]:
    """预检方案列表是否违反单层原则、参数约束或与既有分支重复，返回可读错误消息列表。"""
    errs: list[str] = []
    for v in variants:
        tid = v.task_id or ""
        if tid not in specs:
            errs.append(f"未知题号 {tid!r}")
            continue
        try:
            composed = api.compose(benchmark, tid, v.params)
        except (ValueError, InterfaceError) as exc:
            errs.append(f"{tid}/{v.name} 参数不合法：{exc}")
            continue
        layers = sorted({info["layer"] for info in (composed.get("changes") or {}).values()})
        if len(layers) != 1:
            errs.append(f"{tid}/{v.name} 违反单分支单层原则（改动层：{layers}）")
            continue
        if _params_signature(specs[tid], v.params) in seen_params.get(tid, set()):
            errs.append(f"{tid}/{v.name} 与既有分支参数重复")
    return errs


def _execute_and_wait_single(
    repo_root: Path,
    benchmark: str,
    branch_id: str,
    run_config: dict[str, Any],
    *,
    poll_interval_sec: float,
    max_wait_sec: float,
    max_noise_retries: int,
) -> dict[str, Any]:
    """提交单次分支运行并轮询至终态；若命中瞬时基础设施故障则按 max_noise_retries 自动重试。"""
    attempts = 0
    last_summary: dict[str, Any] = {}
    while attempts <= max_noise_retries:
        attempts += 1
        submitted = api.run(benchmark, branch_id, dict(run_config))
        run_id = submitted["run_id"]
        deadline = time.monotonic() + max_wait_sec
        rec = submitted
        while str(rec.get("status") or "") not in TERMINAL_RUN_STATES:
            if time.monotonic() >= deadline:
                return {
                    "run_id": run_id,
                    "attempts": attempts,
                    "is_clean": False,
                    "is_dry_run": False,
                    "reward": None,
                    "hard_noise": ["timeout"],
                    "tokens": 0,
                    "tool_calls": 0,
                }
            time.sleep(poll_interval_sec)
            rec = api.status(benchmark, run_id)

        last_summary = _inspect_completed_run(repo_root, benchmark, rec)
        last_summary["run_id"] = run_id
        last_summary["attempts"] = attempts
        if last_summary["is_clean"] or last_summary["is_dry_run"]:
            return last_summary
        # 只有全部硬噪声都属于瞬时网络/镜像/限流噪声时才自动重试。
        if not all(code in TRANSIENT_NOISE_CODES for code in last_summary["hard_noise"]):
            break
    return last_summary


def run_evolution_round(
    benchmark: str,
    *,
    planner: str = "grid",
    plan_path: str | Path | None = None,
    goal: str = "",
    planner_model: str | None = None,
    max_branches: int = 4,
    verify_k: int = 3,
    run_config: dict[str, Any] | None = None,
    dry_run: bool = False,
    cleanup_unaccepted: bool = True,
    max_noise_retries: int = 1,
    max_noise_rate: float = 0.15,
    poll_interval_sec: float = 5.0,
    max_wait_sec: float = 7200.0,
    task_filter: set[str] | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """执行一整轮全自动协同进化闭环，实时写盘 round_report.json 与 verified_branches.json 并返回汇总字典。"""
    round_id = new_id("evolve")
    out_root = repo_root / "benchmarks" / benchmark / "output" / "evolution" / round_id
    out_root.mkdir(parents=True, exist_ok=True)
    report_path = out_root / "round_report.json"
    verified_path = out_root / "verified_branches.json"

    cfg = dict(run_config or {})
    if dry_run:
        cfg["dry_run"] = True

    specs, seen_params, base_means = _collect_existing_context(repo_root, benchmark)

    if plan_path:
        candidates = load_variants(plan_path)[:max_branches]
    elif planner == "llm":
        candidates = propose_llm_candidates(
            benchmark, specs, seen_params, base_means, max_branches=max_branches, goal=goal, model=planner_model, task_filter=task_filter
        )
    elif planner == "grid":
        candidates = discover_grid_candidates(benchmark, specs, seen_params, max_branches=max_branches, task_filter=task_filter)
    else:
        raise ValueError(f"未知 planner 模式：{planner!r}（可选：grid | llm）")

    funnel = {
        "proposed": len(candidates),
        "single_layer_passed": 0,
        "materialized": 0,
        "dual_accepted": 0,
        "r1_clean_finished": 0,
        "r1_valid_drop": 0,
        "verified_drop_k": 0,
    }
    records: list[dict[str, Any]] = []
    verified_branches: list[dict[str, Any]] = []
    total_trials = 0
    noisy_trials = 0
    circuit_broken = False
    circuit_reason: str | None = None

    def _flush(state_label: str) -> dict[str, Any]:
        payload = {
            "schema": "evolution-round-v1",
            "round_id": round_id,
            "benchmark": benchmark,
            "planner": "plan_file" if plan_path else planner,
            "dry_run": dry_run,
            "verify_k": verify_k,
            "state": state_label,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "trial_stats": {
                "total_trials": total_trials,
                "noisy_trials": noisy_trials,
                "noise_rate": round(noisy_trials / total_trials, 4) if total_trials else 0.0,
            },
            "circuit_broken": circuit_broken,
            "circuit_reason": circuit_reason,
            "funnel": funnel,
            "branches": records,
            "verified_branch_ids": [v["branch_id"] for v in verified_branches],
            "report_path": str(report_path),
            "verified_path": str(verified_path),
        }
        write_json(report_path, payload)
        write_json(verified_path, verified_branches)
        return payload

    _flush("running")

    for item in candidates:
        tid = item.task_id or ""
        entry: dict[str, Any] = {
            "task_id": tid,
            "variant": item.name,
            "params": dict(item.params),
            "reason": item.reason,
            "branch_id": None,
            "layer": None,
            "stage": "proposed",
            "rejection": None,
            "base_mean": base_means.get(tid),
            "trials": [],
            "metrics": None,
        }
        records.append(entry)

        if tid not in specs:
            entry.update(stage="rejected_spec", rejection=f"未知题号：{tid}")
            _flush("running")
            continue

        # 门禁 1：组合合法性与单分支单环境层硬约束。
        try:
            composed = api.compose(benchmark, tid, item.params)
        except (ValueError, InterfaceError) as exc:
            entry.update(stage="rejected_compose", rejection=str(exc))
            _flush("running")
            continue

        changed_layers = sorted({info["layer"] for info in (composed.get("changes") or {}).values()})
        if len(changed_layers) != 1:
            entry.update(
                stage="rejected_multi_layer",
                rejection=f"违反单分支单层原则：改动了 {len(changed_layers)} 个层 ({changed_layers})",
            )
            _flush("running")
            continue

        entry["layer"] = changed_layers[0]
        funnel["single_layer_passed"] += 1

        # 门禁 2：原子物化与正反例双测验收。
        try:
            mat = api.materialize(
                benchmark,
                tid,
                selection=item.params,
                name=item.name,
                recipe={"variant": item.name, "reason": item.reason, "round_id": round_id, "auto_evolve": True},
            )
        except (FileExistsError, ValueError, InterfaceError) as exc:
            entry.update(stage="rejected_materialize", rejection=str(exc))
            _flush("running")
            continue

        bid = mat["branch_id"]
        entry["branch_id"] = bid
        seen_params[tid].add(_params_signature(specs[tid], item.params))
        funnel["materialized"] += 1

        try:
            acc_report = api.acceptance(benchmark, bid)
            acc_ok, acc_msg = _check_dual_acceptance(acc_report)
        except Exception as exc:
            acc_ok, acc_msg = False, f"验收执行异常：{exc}"

        if not acc_ok:
            entry.update(stage="rejected_acceptance", rejection=acc_msg)
            if cleanup_unaccepted:
                try:
                    api.delete(benchmark, bid)
                    entry["cleaned_up"] = True
                except Exception:
                    pass
            _flush("running")
            continue

        funnel["dual_accepted"] += 1
        entry["stage"] = "accepted"
        _flush("running")

        # 阶段 3：r1 首轮初筛与硬噪声剥离。
        r1 = _execute_and_wait_single(
            repo_root,
            benchmark,
            bid,
            cfg,
            poll_interval_sec=poll_interval_sec,
            max_wait_sec=max_wait_sec,
            max_noise_retries=max_noise_retries,
        )
        entry["trials"].append(r1)

        if r1["is_dry_run"]:
            entry["stage"] = "dry_run_planned"
            _flush("running")
            continue

        total_trials += 1
        if not r1["is_clean"]:
            noisy_trials += 1
            entry.update(stage="noisy_stripped", rejection=f"r1 命中硬噪声已剥离：{r1['hard_noise']}")
            if total_trials >= 4 and (noisy_trials / total_trials) > max_noise_rate:
                circuit_broken = True
                circuit_reason = f"单轮硬噪声率 {noisy_trials}/{total_trials} ({noisy_trials / total_trials:.1%}) 超过阈值 {max_noise_rate:.0%}，自动熔断暂停"
                _flush("circuit_broken")
                break
            _flush("running")
            continue

        funnel["r1_clean_finished"] += 1
        base_ref = entry["base_mean"] if entry["base_mean"] is not None else 1.0
        r1_score = float(r1["reward"])
        if r1_score >= base_ref - 1e-4:
            entry["stage"] = "saturated_no_drop"
            entry["metrics"] = {
                "k": 1,
                "mean_score": round(r1_score, 4),
                "base_mean": entry["base_mean"],
                "paired_drop": round(r1_score - base_ref, 4) if entry["base_mean"] is not None else None,
                "retention": round(r1_score / base_ref, 4) if entry["base_mean"] and base_ref > 1e-6 else None,
                "pass_hat_k": False,
            }
            _flush("running")
            continue

        # 阶段 4：r1 确认无噪有效掉分 -> 自动补跑 r2..rk 复核确认。
        funnel["r1_valid_drop"] += 1
        entry["stage"] = "verifying_k"
        _flush("running")

        while sum(1 for t in entry["trials"] if t["is_clean"]) < verify_k and len(entry["trials"]) < verify_k + 1:
            rk = _execute_and_wait_single(
                repo_root,
                benchmark,
                bid,
                cfg,
                poll_interval_sec=poll_interval_sec,
                max_wait_sec=max_wait_sec,
                max_noise_retries=max_noise_retries,
            )
            entry["trials"].append(rk)
            total_trials += 1
            if not rk["is_clean"]:
                noisy_trials += 1

        clean_runs = [t for t in entry["trials"] if t["is_clean"] and t["reward"] is not None]
        scores = [float(t["reward"]) for t in clean_runs]
        k_done = len(scores)
        mean_val = round(sum(scores) / k_done, 4)
        paired_drop = round(mean_val - base_ref, 4)
        retention = round(mean_val / base_ref, 4) if base_ref > 1e-6 else None
        pass_at_k = max(scores) >= 1.0 - 1e-6
        pass_hat_k = k_done >= verify_k and min(scores) >= 1.0 - 1e-6
        avg_tokens = round(sum(t["tokens"] for t in clean_runs) / k_done, 1)
        avg_tools = round(sum(t["tool_calls"] for t in clean_runs) / k_done, 1)

        entry["metrics"] = {
            "k": k_done,
            "scores": [round(s, 4) for s in scores],
            "mean_score": mean_val,
            "base_mean": entry["base_mean"],
            "paired_drop": paired_drop,
            "retention": retention,
            "pass_at_k": pass_at_k,
            "pass_hat_k": pass_hat_k,
            "avg_tokens": avg_tokens,
            "avg_tool_calls": avg_tools,
        }

        if k_done >= verify_k and paired_drop < -1e-4:
            funnel["verified_drop_k"] += 1
            entry["stage"] = "verified_hard_branch"
            verified_branches.append({
                "branch_id": bid,
                "task_id": tid,
                "layer": entry["layer"],
                "params": entry["params"],
                "reason": entry["reason"],
                "metrics": entry["metrics"],
            })
        else:
            entry["stage"] = "recheck_rebounded_or_incomplete"

        if total_trials >= 4 and (noisy_trials / total_trials) > max_noise_rate:
            circuit_broken = True
            circuit_reason = f"单轮硬噪声率 {noisy_trials}/{total_trials} ({noisy_trials / total_trials:.1%}) 超过阈值 {max_noise_rate:.0%}，自动熔断暂停"
            _flush("circuit_broken")
            break

        _flush("running")

    return _flush("circuit_broken" if circuit_broken else "completed")


def run_multi_rounds(
    benchmark: str,
    *,
    rounds: int = 1,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """连续执行多轮协同进化闭环；任一轮触发环境噪声熔断或无新候选可生成时自动提前安全停止。"""
    history: list[dict[str, Any]] = []
    for idx in range(rounds):
        report = run_evolution_round(benchmark, **kwargs)
        history.append(report)
        if report["circuit_broken"] or report["funnel"]["proposed"] == 0:
            break
    return history


def main(argv: list[str] | None = None) -> int:
    """命令行入口：python3 -B -m env_interface.evolve <评测名> [选项]。"""
    parser = argparse.ArgumentParser(
        prog="python3 -B -m env_interface.evolve",
        description="协同进化全自动闭环编排器（开方 → 单层门禁 → 双测验收 → r1 初筛与除噪 → k 轮复核入库）。",
    )
    parser.add_argument("benchmark", help="已注册评测标识（通过 python3 -m env_interface benchmarks 查看）")
    parser.add_argument("--planner", choices=("grid", "llm"), default="grid", help="候选方案生成模式：grid（单层枚举）或 llm（opencode Evaluator Agent）")
    parser.add_argument("--plan", help="直接读取现成的方案 YAML/JSON 文件（优先于 --planner）")
    parser.add_argument("--goal", default="", help="--planner llm 时的补充演化目标")
    parser.add_argument("--planner-model", help="--planner llm 时指定给 opencode run 的模型")
    parser.add_argument("--task", action="append", default=[], help="可选限定只演化指定的 task_id（可重复传入）")
    parser.add_argument("--rounds", type=int, default=1, help="连续自动演化的轮数（默认 1）")
    parser.add_argument("--max-branches", type=int, default=3, help="每轮最多尝试生成的分支数（默认 3）")
    parser.add_argument("--verify-k", type=int, default=3, help="有效掉分复核入库所需的最少无噪试次数 k（默认 3）")
    parser.add_argument("--run-config", default="{}", help="传给 api.run 的 JSON 配置对象（如框架、模型、预算）")
    parser.add_argument("--dry-run", action="store_true", help="干跑演练：真实执行单层校验、物化与双测验收，但评测步以 dry_run 模式演练")
    parser.add_argument("--keep-unaccepted", action="store_true", help="保留未通过验收的分支目录供排障（默认自动清理删除）")
    parser.add_argument("--max-noise-retries", type=int, default=1, help="命中瞬时基础设施噪声时的自动重试次数（默认 1）")
    parser.add_argument("--max-noise-rate", type=float, default=0.15, help="单轮硬噪声熔断阈值（默认 0.15）")
    parser.add_argument("--poll-sec", type=float, default=5.0, help="轮询运行状态的间隔秒数（默认 5）")
    parser.add_argument("--max-wait-sec", type=float, default=7200.0, help="单次试次最长等待秒数（默认 7200）")

    args = parser.parse_args(argv)
    try:
        run_cfg = json.loads(args.run_config) if args.run_config else {}
        task_set = set(args.task) if args.task else None
        results = run_multi_rounds(
            args.benchmark,
            rounds=max(1, args.rounds),
            planner=args.planner,
            plan_path=args.plan,
            goal=args.goal,
            planner_model=args.planner_model,
            max_branches=max(1, args.max_branches),
            verify_k=max(1, args.verify_k),
            run_config=run_cfg,
            dry_run=args.dry_run,
            cleanup_unaccepted=not args.keep_unaccepted,
            max_noise_retries=max(0, args.max_noise_retries),
            max_noise_rate=args.max_noise_rate,
            poll_interval_sec=max(0.1, args.poll_sec),
            max_wait_sec=max(10.0, args.max_wait_sec),
            task_filter=task_set,
        )
    except (InterfaceError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2

    out = results[0] if len(results) == 1 else {"rounds": len(results), "reports": results}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
