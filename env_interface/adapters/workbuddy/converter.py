"""把 WorkBuddy 旧版的题目接口文件 interface.yaml 转换成统一协议 v1 的清单，即 spec.py 的 WorkBuddyTaskSpec（manifest.json）。

旧文件按 <subset>/<task_id>/interface.yaml 存放，
  现存的在归档目录 benchmarks/workbuddy/env_harness/catalog.archive/ v1-20261129/ 下。
它的顶层是 task_id、subset、dataset_dir、objective、mutator_module 等字段，
  parameters 里每个参数自带 enum、value_descriptions、mutator 等字段；转换结果就是 task-packages/tasks/<task_id>/manifest.json 的形状。
本模块只有两个入口：load_interface_yaml() 读文件，convert_interface() 做转换，都是纯函数，不写磁盘。
题包目录里现行的 manifest.json 是按题修订过的版本，字段形状与转换结果相同，取值不保证逐项一致。

以归档里的 office 题 drug-inventory-split-L2-006 为例，关键字段的对应关系（左旧右新）：

    task_id                              -> id
    subset、dataset_dir                  -> 原样保留；runtime.source 另记 <dataset_dir>/tasks/<task_id>
    objective.user_goal                  -> description
    objective.verifier_coverage          -> scoring.verifier_coverage 和 scoring.rule（同一段文本）
    mutator_module、oracle_module        -> runtime 下的同名字段
    tracked_files、forbidden_leak_tokens -> runtime 下的同名字段
    parameters[].layer                   -> 同名；旧层名 feedback_verification 归一化成 feedback
    parameters[].enum                    -> options[].value；enum 非空时 type 固定成 select
    parameters[].value_descriptions      -> options[].description（按取值的字符串形式对上）
    parameters[].description             -> effect
    grading_compatibility、comparable_to_parent、mutator、linked_mutations -> 原样保留

旧文件里没有的东西由转换器补出：presets 由 _build_presets() 自动生成（一个 original，加上每个非默认取值各一个）；
difficulty、category 优先取旧文件里的值，没有时取原题 task.toml 的 [metadata] 段；workdir 固定是 /workspace；
version 固定是 1.0.0。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from ...spec.layers import normalize_layer
from ...spec.schema import Option, Preset
from .spec import LinkedMutation, WorkBuddyDimension, WorkBuddyTaskSpec


def _slug(text: str) -> str:
    """把任意文本归一化成能当预设名用的短标识：只保留 [A-Za-z0-9_.-]，其余字符（连成一串的算一个）换成 "-"，再去掉首尾的 "-"、"_"、"."；结果为空时返回 "variant"。

    例："rows 5000" -> "rows-5000"，"p1/a b" -> "p1-a-b"，"中文" -> "variant"。
    """
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text)).strip("-_.")
    return cleaned or "variant"


def _load_structured(path: Path) -> dict[str, Any]:
    """读取一个映射文件并返回字典：先按 YAML 解析（yaml.safe_load），环境里没有 PyYAML 时按 JSON 解析。

    归档里的 interface.yaml 是 JSON 语法的文本，所以两种方式读出来的内容相同。
    内容不是对象映射时抛 ValueError。
    """
    text = path.read_text(encoding="utf-8")
    try:
        import yaml

        data = yaml.safe_load(text)
    except ImportError:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: 预期为对象映射")
    return data


def _read_task_toml(path: Path) -> dict[str, Any]:
    """读取原题的 task.toml 并返回解析后的字典；文件不存在，或没有 tomllib、解析失败时返回空字典。

    convert_interface 只用它的 [metadata] 段（difficulty、category）补字段。
    """
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8")
    try:
        import tomllib

        return tomllib.loads(raw)
    except Exception:
        return {}


def _build_presets(
    parameters: list[WorkBuddyDimension],
    user_goal: str,
) -> list[Preset]:
    """按维度的候选取值自动生成预设列表：第一个是 original（原题基线，params 为空），之后每个维度的每个非默认取值各一个预设，也就是"一次只改一个维度"。

    预设 id 一般就是取值本身（经 _slug 归一化），如 boundary_profile 的 clean_no_traps；取值是纯数字或不超过 3 个字符时带上维度名，
      如 data_seed 的 1 变成 data_seed-1，避免出现一个光秃秃的 "1"；id 已经被占用时也改用 <维度>-<取值>。
    label 是 "<维度>=<取值>"，question 是 "[<兼容等级> 类] " 加上该取值的说明（没有说明时用维度的 effect）。
    例：drug-inventory-split-L2-006 转换后共 16 个预设：original，加 15 个单变量预设，如
    {"id": "data_seed-1", "label": "data_seed=1", "params": {"data_seed": 1},
     "question": "[B 类] 种子 1 生成的全新 300 行数据表与新 RECORD_ID（……）"}。
    """
    presets: list[Preset] = [
        Preset(
            id="original",
            label="原题基线",
            params={},
            question=f"原题基线对照：{user_goal}" if user_goal else "原题基线对照",
        )
    ]
    used_ids = {"original"}
    for dim in parameters:
        for opt in dim.options:
            if opt.value == dim.default:
                continue
            val_str = str(opt.value)
            # 纯数字或短值带上维度名避免语义不清或冲突
            candidate = _slug(f"{dim.name}-{val_str}" if (val_str.isdigit() or len(val_str) <= 3) else val_str)
            if candidate in used_ids:
                candidate = _slug(f"{dim.name}-{val_str}")
            used_ids.add(candidate)
            compat = f"[{dim.grading_compatibility} 类] " if dim.grading_compatibility else ""
            presets.append(
                Preset(
                    id=candidate,
                    label=f"{dim.name}={opt.value}",
                    params={dim.name: opt.value},
                    question=f"{compat}{opt.description or dim.effect}",
                )
            )
    return presets


def convert_interface(
    raw: dict[str, Any],
    *,
    task_toml: dict[str, Any] | None = None,
    title: str | None = None,
) -> WorkBuddyTaskSpec:
    """把一份 interface.yaml 的字典转换成 WorkBuddyTaskSpec；task_toml 是原题 task.toml 解析出的字典，可省略；title 省略时依次取旧文件的 title、task_id。

    以 office 题 drug-inventory-split-L2-006 的 judge_mode 维度为例，旧文件里是：
        {"name": "judge_mode", "layer": "feedback_verification", "type": "string", "default": "rule_only",
         "enum": ["rule_only", "rule_plus_llm", "rule_strict_sheetname"],
         "value_descriptions": {"rule_only": "默认 15 项确定性规则检查", ...}, "grading_compatibility": "C",
         "comparable_to_parent": false, "mutator": "mutators:mutate_judge_mode",
         "description": "控制验证阶段启用的判分器组合与严格程度（……）", "linked_mutations": [...]}
    转换结果（to_manifest() 的输出）里对应的是：
        {"name": "judge_mode", "layer": "feedback", "type": "select", "default": "rule_only",
         "label": "judge_mode", "effect": "控制验证阶段启用的判分器组合与严格程度（……）",
         "options": [{"value": "rule_only", "label": "rule_only", "description": "默认 15 项确定性规则检查"}, ...],
         "comparable_to_parent": false, "grading_compatibility": "C", "mutator": "mutators:mutate_judge_mode",
         "linked_mutations": [{"target": "runtime job config / tests/grading/eval_core.py", "action": "……"}]}
    要点：enum 非空时 type 固定成 select；label 缺省取维度名；comparable_to_parent 没写时按兼容等级推，C 类为 False，其余为 True。
    顶层字段的对应关系见模块说明。
    缺少 task_id、subset、dataset_dir，
      或某个参数缺少 name、default 时抛 KeyError；layer 既不是四层名也不是旧别名 feedback_verification 时抛 ValueError。
    """
    task_id = str(raw["task_id"])
    subset = str(raw["subset"])
    dataset_dir = str(raw["dataset_dir"])
    objective = raw.get("objective") or {}
    user_goal = str(objective.get("user_goal") or "")
    verifier_coverage = str(objective.get("verifier_coverage") or "")

    meta = (task_toml or {}).get("metadata") or {}
    difficulty = str(raw.get("difficulty") or meta.get("difficulty") or "")
    category = str(raw.get("category") or meta.get("category") or "")

    dimensions: list[WorkBuddyDimension] = []
    defaults: dict[str, Any] = {}
    for p in raw.get("parameters") or []:
        name = str(p["name"])
        layer = normalize_layer(str(p.get("layer", "initial_state")))
        default = p["default"]
        defaults[name] = default
        vdescs = {str(k): str(v) for k, v in (p.get("value_descriptions") or {}).items()}
        enum_vals = list(p.get("enum") or [])
        options = [
            Option(
                value=val,
                label=str(val),
                description=vdescs.get(str(val), ""),
            )
            for val in enum_vals
        ]
        compat = str(p["grading_compatibility"]) if p.get("grading_compatibility") else None
        # 旧文件没写 comparable_to_parent 时按兼容等级推：C 类意味着评分口径变了，默认不可比。
        comparable = bool(p.get("comparable_to_parent", compat in (None, "A", "B")))
        linked = [
            LinkedMutation(target=str(item["target"]), action=str(item["action"]))
            for item in (p.get("linked_mutations") or [])
        ]
        dimensions.append(
            WorkBuddyDimension(
                name=name,
                label=str(p.get("label") or name),
                layer=layer,
                type="select" if options else str(p.get("type", "string")),
                default=default,
                effect=str(p.get("description") or p.get("effect") or ""),
                options=options,
                comparable_to_parent=comparable,
                grading_compatibility=compat,  # type: ignore[arg-type]
                mutator=str(p.get("mutator") or ""),
                linked_mutations=linked,
            )
        )

    presets = _build_presets(dimensions, user_goal)
    constraints = [
        "分支从只读上游数据集干净构建，物化后强制执行 start-state 校验与防泄漏隔离审计。",
    ]
    if subset == "web":
        constraints.append("涉及 public-assets/ 的改动须三处成对同步（workspace.tar.gz 两处 + tests/web/verify-assets/）。")

    runtime: dict[str, Any] = {
        # runtime.source 只是记录原题的位置；加载题包时 WorkBuddyTask 按 dataset_dir 和题号重新拼出这个路径，不读它。
        "source": f"{dataset_dir}/tasks/{task_id}",
        "workdir": "/workspace",
        "mutator_module": str(raw.get("mutator_module") or "mutators.py"),
        "oracle_module": raw.get("oracle_module"),
        "tracked_files": [str(f) for f in (raw.get("tracked_files") or [])],
        "forbidden_leak_tokens": [str(t) for t in (raw.get("forbidden_leak_tokens") or [])],
    }

    return WorkBuddyTaskSpec(
        id=task_id,
        version="1.0.0",
        title=title or str(raw.get("title") or task_id),
        difficulty=difficulty,
        category=category,
        subset=subset,  # type: ignore[arg-type]
        dataset_dir=dataset_dir,
        description=user_goal,
        defaults=defaults,
        parameters=dimensions,
        presets=presets,
        constraints=constraints,
        scoring={
            # 旧文件只有 verifier_coverage 一段文本；原生侧读 scoring.verifier_coverage 或 scoring.rule，两处写同一段。
            "rule": verifier_coverage,
            "verifier_coverage": verifier_coverage,
        },
        runtime=runtime,
    )


def load_interface_yaml(
    path: str | Path,
    *,
    bench_dir: Path | None = None,
) -> WorkBuddyTaskSpec:
    """读取一份 interface.yaml（也接受同结构的 JSON 文件）并转换成 WorkBuddyTaskSpec；不写磁盘。

    给了 bench_dir 时，顺带读 <bench_dir>/<dataset_dir>/tasks/<task_id>/task.toml，用它的 [metadata] 补 difficulty 和 category。
    例：对归档里的 office/drug-inventory-split-L2-006/interface.yaml 传 bench_dir=<项目根>/benchmarks/workbuddy，
      得到的 difficulty 是 "easy"、category 是 "data-file-ops"，都来自原题的 task.toml。
    文件不是对象映射时抛 ValueError；缺必填字段时抛 KeyError。
    """
    p = Path(path)
    raw = _load_structured(p)
    task_toml: dict[str, Any] = {}
    if bench_dir is not None:
        toml_path = bench_dir / str(raw["dataset_dir"]) / "tasks" / str(raw["task_id"]) / "task.toml"
        task_toml = _read_task_toml(toml_path)
    return convert_interface(raw, task_toml=task_toml)
