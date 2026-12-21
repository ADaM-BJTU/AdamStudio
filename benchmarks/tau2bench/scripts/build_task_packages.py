"""从 EditKit 的 τ²-Bench BranchBench-20 案例生成 20 个统一协议 v1 题包。

上游：benchmarks/tau2bench/kit/ 下的 catalog.json 与 cases/tau2/*.json（EditKit 1.0，tau2-bench 提交 f8de30c）。
下游：benchmarks/tau2bench/task-packages/tasks/<题号>/manifest.json 与 instruction.md。

每题有两个可调维度：
- 案例自带的一个编辑旋钮（initial_state.initialization_actions / location_disclosure / authorization_scope /
  address_acknowledgment / post_change_feedback），预设 control 与 branch（C 组另有 address_first）；
- seed（整数选择，取案例给出的三个种子），决定用户模拟器随机性与该种子对应的固定历史/开场。
运行时由 worker 调 envkit.prepare 把参数翻译成评测端封套（task、user_controller、forced_history、max_steps）。

例：运行 python3 -B benchmarks/tau2bench/scripts/build_task_packages.py，
  TAU-C05 得到含 authorization_scope（A/B/C）与 seed（301/302/303）两个维度的清单，预设 control/branch/address_first。
"""
from __future__ import annotations

import json
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1]
KIT = BENCH / "kit"
CASES = KIT / "cases" / "tau2"
TASKS = BENCH / "task-packages" / "tasks"


def reward_basis(case: dict) -> list[str]:
    criteria = case["original"].get("evaluation_criteria") or {}
    return [str(item) for item in (criteria.get("reward_basis") or [])]


def instruction_of(case: dict) -> str:
    """把案例的中文摘要整理成可读题面（真正的对话由 tau2 用户模拟器驱动）。"""
    seeds = case.get("seeds") or []
    budget = case.get("budget") or {}
    knobs = case.get("knobs") or []
    lines = [
        f"# τ²-Bench · BranchBench-20 · {case.get('domain', '')}",
        "",
        f"题号：{case['case_id']}",
        f"原题 ID：{case.get('source_id', '')}（域内索引 {case.get('source_index', '')}）",
        "",
        "## 用户诉求",
        case.get("request_zh", "").strip(),
        "",
        "## 起点",
        f"{case.get('start_zh', '')} · 对照：{case.get('control_zh', '')}",
        "",
        "## 期望结果",
        case.get("expected_zh", "").strip(),
        "",
        "## 可调维度",
    ]
    for knob in knobs:
        options = " / ".join(f"{value}（{(knob.get('labels_zh') or {}).get(value, value)}）" for value in knob["enum"])
        lines.append(f"- {knob.get('label_zh', knob['id'])}（`{knob['id']}`）：默认 {knob['default']}；可选 {options}")
    lines.append(f"- 种子 `seed`：{' / '.join(str(seed) for seed in seeds)}")
    lines.extend([
        "",
        "## 预算与来源",
        f"- 最多 {budget.get('limit')} 个 {budget.get('unit')}（含固定前缀已用步数）",
        f"- 来源：tau2-bench 提交 f8de30c 的 telecom/retail 任务，种子 {seeds}",
    ])
    basis = reward_basis(case)
    if basis:
        lines.extend(["", "## 评分依据", f"reward_basis = {basis}"])
    return "\n".join(lines) + "\n"


def parameter_of_knob(knob: dict) -> dict:
    labels = knob.get("labels_zh") or {}
    options = [
        {"value": value, "label": labels.get(value, str(value)), "description": labels.get(value, str(value))}
        for value in knob["enum"]
    ]
    changed = [labels.get(v, str(v)) for v in knob["enum"] if v != knob["default"]]
    return {
        "name": knob["id"],
        "layer": knob.get("layer", "interaction"),
        "type": "select",
        "default": knob["default"],
        "label": knob.get("label_zh") or knob["id"],
        "effect": "；".join(changed),
        "options": options,
        "comparable_to_parent": True,
        "grading_compatibility": "A",
    }


def seed_parameter(case: dict) -> dict:
    seeds = [int(seed) for seed in case["seeds"]]
    return {
        "name": "seed",
        "layer": "interaction",
        "type": "select",
        "default": seeds[0],
        "label": "用户模拟器种子",
        "effect": "选择该题的一枚种子：影响用户模拟器的随机事件与该种子对应的固定历史/开场话术；对照两侧必须同种子。",
        "options": [{"value": seed, "label": f"种子 {seed}", "description": f"该题登记的三个种子之一：{seed}"} for seed in seeds],
        "comparable_to_parent": True,
        "grading_compatibility": "A",
    }


def preset_of(case: dict, name: str, variant: dict, knob: dict) -> dict:
    default = knob["default"]
    params = {key: value for key, value in (variant.get("set") or {}).items() if value != default}
    description = variant.get("description_zh") or name
    label = "原题对照 control" if name == "control" else f"{name} · {description}"
    return {
        "id": name,
        "label": label,
        "params": params,
        "question": variant.get("metric_zh") or description,
    }


def build_one(case: dict) -> dict:
    case_id = case["case_id"]
    knobs = case.get("knobs") or []
    if len(knobs) != 1:
        raise ValueError(f"{case_id} 应只有一个编辑旋钮，实际 {len(knobs)}")
    knob = knobs[0]
    defaults = {knob["id"]: knob["default"], "seed": int(case["seeds"][0])}
    variants = case.get("variants") or {}
    order = [name for name in ("control", "branch", "address_first") if name in variants]
    presets = [preset_of(case, name, variants[name], knob) for name in order]
    notes = list(case.get("notes_zh") or [])
    constraints = notes + [
        f"来源：τ²-Bench BranchBench-20（tau2-bench f8de30c）的 {case.get('domain')} 任务 {case.get('source_id')}（域内索引 {case.get('source_index')}）。",
        "B/C/D 组必须用 control 作对照，不能用 native：两侧的开场、已完成操作和剩余预算才一致。",
        "C/D 组用固定前缀回放：按顺序执行工具动作并核对回显，从剩余步数接手，不重置步数。",
        "同一分支做对照时两侧使用同一个 seed；seed 影响用户模拟器话术与固定历史。",
        "原题任务、评分条件与固定前缀只供评测端使用，不向被测 Agent 披露。",
    ]
    budget = case.get("budget") or {}
    return {
        "id": case_id,
        "version": "1.0.0",
        "title": case.get("title_zh") or case.get("request_zh") or case_id,
        "difficulty": "",
        "category": case.get("domain", ""),
        "description": case.get("request_zh", ""),
        "domain": case.get("domain", ""),
        "source_id": case.get("source_id", ""),
        "source_index": case.get("source_index"),
        "request_zh": case.get("request_zh", ""),
        "start_zh": case.get("start_zh", ""),
        "control_zh": case.get("control_zh", ""),
        "expected_zh": case.get("expected_zh", ""),
        "defaults": defaults,
        "parameters": [parameter_of_knob(knob), seed_parameter(case)],
        "presets": presets,
        "constraints": constraints,
        "scoring": {
            "method": "tau2-evaluator",
            "reward_basis": reward_basis(case),
            "rule": "tau2 官方 evaluate_simulation：reward 为 reward_basis 各分项的乘积，取值 0 或 1。",
            "max_steps": int(budget.get("limit") or 0),
            "budget_unit": budget.get("unit", "orchestrator_steps"),
        },
        "runtime": {
            "source": f"kit/cases/tau2/{case_id}.json",
            "domain": case.get("domain", ""),
            "source_id": case.get("source_id", ""),
            "source_index": case.get("source_index"),
            "simulator": (case.get("runtime_inputs") or {}).get("simulator"),
            "family": (case.get("runtime_inputs") or {}).get("family"),
            "seeds": [int(seed) for seed in case.get("seeds") or []],
            "max_steps": int(budget.get("limit") or 0),
        },
    }


def main() -> None:
    rows = json.loads((KIT / "catalog.json").read_text(encoding="utf-8"))["cases"]
    TASKS.mkdir(parents=True, exist_ok=True)
    for row in rows:
        case = json.loads((CASES / f"{row['case_id']}.json").read_text(encoding="utf-8"))
        manifest = build_one(case)
        directory = TASKS / row["case_id"]
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (directory / "instruction.md").write_text(instruction_of(case), encoding="utf-8")
    print(f"wrote {len(rows)} task packages under {TASKS}")


if __name__ == "__main__":
    main()
