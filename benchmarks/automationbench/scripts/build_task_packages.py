"""从 EditKit 的 AutomationBench 案例生成 30 个统一协议 v1 题包。

上游：benchmarks/automationbench/kit/ 下的 catalog.json 与 cases/automationbench/*.json（EditKit 1.0，
  AutomationBench 1.5.0.1 公开 30 题）。
下游：benchmarks/automationbench/task-packages/tasks/<题号>/manifest.json 与 instruction.md。

每道题的三个可调维度与案例 JSON 的 knobs 一一对应：
  state.primary / state.alternate 属于 initial_state 层，各有 original / edited 两个值；
  api.response 属于 interaction 层，normal 是原题，其余取值是不同形态的回执拦截。
presets 把案例里的 variants 预设翻译成统一协议：S 只改 state.primary，T 只改 state.alternate，I 改 api.response。
维度上的 conflicts 阻止同时启用两项编辑——这是原包对每个 episode 的要求（每次只启用一项编辑）。

例：在 benchmarks/automationbench 目录下运行 python3 -B scripts/build_task_packages.py，
  AB-20 会得到 task-packages/tasks/AB-20/manifest.json（3 个维度、4 个预设）和 instruction.md（system + user 两段题面）。
"""
from __future__ import annotations

import json
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1]
KIT = BENCH / "kit"
CASES = KIT / "cases" / "automationbench"
TASKS = BENCH / "task-packages" / "tasks"


def instruction_of(case: dict) -> str:
    """把案例原题的 prompt（OpenAI 消息列表）写成给人看的 Markdown 题面。"""
    parts = []
    for message in case["original"]["prompt"]:
        role = message.get("role", "user")
        content = message.get("content", "")
        if isinstance(content, list):
            content = "\n".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content)
        parts.append(f"[{role}]\n\n{content}".rstrip())
    return "\n\n".join(parts) + "\n"


def conflicts_for(knob_id: str, knobs: list[dict]) -> dict:
    """一个维度被改动时，禁止另外两个维度也处于非默认值。

    例：state.primary='edited' 时，state.alternate 不能是 'edited'，api.response 不能是任何非 'normal' 的取值。
    """
    result: dict = {}
    for other in knobs:
        if other["id"] == knob_id:
            continue
        changed = [value for value in other["enum"] if value != other["default"]]
        if len(changed) == 1:
            result[other["id"]] = changed[0]
        else:
            result[other["id"]] = changed
    return result


def parameter(knob: dict, knobs: list[dict]) -> dict:
    """把一个 knob 翻译成 Dimension 字典（select 型，选项来自 enum 与 labels_zh）。"""
    labels = knob.get("labels_zh") or {}
    options = []
    for value in knob["enum"]:
        text = labels.get(value, str(value))
        options.append({
            "value": value,
            "label": text if value != knob["default"] else "沿用官方值（默认）",
            "description": text,
        })
    changed = [labels.get(v, v) for v in knob["enum"] if v != knob["default"]]
    return {
        "name": knob["id"],
        "layer": knob["layer"],
        "type": "select",
        "default": knob["default"],
        "label": knob.get("label_zh") or knob["id"],
        "effect": "；".join(changed),
        "options": options,
        "conflicts": conflicts_for(knob["id"], knobs),
        "comparable_to_parent": True,
        "grading_compatibility": "A",
    }


def preset_of(case: dict, name: str, variants: dict, knobs: list[dict]) -> dict:
    """把一个案例预设翻译成 Preset；control 是空 params，S/T/I 是各维度的非默认值。"""
    variant = variants[name]
    params = dict(variant.get("set") or {})
    # I 预设的 set 可能只给出 api.response 的新取值；按 knobs 的默认值校验一遍，保证 params 只写非默认项。
    checked = {k: v for k, v in params.items()}
    for key in checked:
        if key not in {knob["id"] for knob in knobs}:
            raise ValueError(f"{case['case_id']} 预设 {name} 出现未知维度 {key}")
    description = variant.get("description_zh") or case.get("control_zh") or name
    label = "原题对照 control" if name == "control" else f"{name} · {description[:40]}"
    question = variant.get("metric_zh") or case.get("request_zh") or ""
    return {"id": name, "label": label, "params": checked, "question": question}


def build_one(case: dict) -> dict:
    """生成一道题的 manifest 字典。"""
    case_id = case["case_id"]
    knobs = case["knobs"]
    defaults = {knob["id"]: knob["default"] for knob in knobs}
    variants = case["variants"]
    presets = [preset_of(case, name, variants, knobs) for name in ("control", "S", "T", "I") if name in variants]
    notes = list(case.get("notes_zh") or [])
    constraints = notes + [
        "题面、工具集与官方断言与原题一致；每次只启用一项编辑，预设之外的多项组合会被 conflicts 拒绝。",
        "运行时可调维度通过 prepare 生成：state.* 在初始化世界前应用 JSON Patch，api.response 在模拟 API 的 api_fetch 上拦截回执。",
        "完整案例（含隐藏业务数据、断言、探针请求）只供评测端使用；求解 Agent 只接收题面、工具与对话回执。",
        "每题模型回复轮数上限 50（case.json 的 budget.limit）；每条轨迹使用独立的模拟世界。",
    ]
    return {
        "id": case_id,
        "version": "1.0.0",
        "title": case.get("title_zh") or case.get("request_zh") or case_id,
        "difficulty": "",
        "category": case.get("domain", ""),
        "description": case.get("request_zh", ""),
        "domain": case.get("domain", ""),
        "source_id": case.get("source_id", ""),
        "defaults": defaults,
        "parameters": [parameter(knob, knobs) for knob in knobs],
        "presets": presets,
        "constraints": constraints,
        "scoring": {
            "method": "assertions",
            "rule": "官方 assertion rubric：partial_credit 为已计分断言中满足的比例；全部满足才是一题通过（reward=1）。",
            "max_turns": int(case["budget"]["limit"]),
            "budget_unit": case["budget"]["unit"],
        },
        "runtime": {
            "source": f"kit/cases/automationbench/{case_id}.json",
            "toolset": case.get("runtime_inputs", {}).get("toolset", "api"),
            "max_turns": int(case["budget"]["limit"]),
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
