"""参数编辑器核心：对单组参数或 AI/人工给出的方案列表做确定性校验、四层归类、差异与可比性推导。
不调用模型。

上游是 registry.EnvInterface（compose / preview / 物化之前校验方案）、core.branch_service.BranchService（各评测的分支服务都经这里校验）和 __main__.py。
本模块只认 spec 里的 TaskSpec / VariantSpec，不认识任何评测。

compose() 是核心，做三件事：
1. 补全并校验单个维度的取值：没给的维度取默认值，值必须在维度的值域内（TaskSpec.normalize）；
2. 校验维度之间的组合规则：被改动的维度上声明的 requires / conflicts，不过就抛 ValueError("组合冲突：…")；
3. 推导三个视图：按四层归类（layers）、相对基线改了什么（changes）、还能不能和原题比（comparability）。

例：SkillsBench 的 econ-detrending-correlation，selection = {'input_revision': 'once'}。
input_revision 声明了 requires = {'feedback': 'disturb*'}，而 feedback 补全后是默认的 'off'，命中不了 'disturb*'，于是抛出

    ValueError: 组合冲突：input_revision='once' 要求 feedback 满足 'disturb*'，当前为 'off'

改成 {'input_revision': 'once', 'feedback': 'disturb-final-3'} 就通过，返回

    {'task_id': 'econ-detrending-correlation',
     'params': {'skill': 'bundled', 'environment_note': 'off', 'input_revision': 'once',
                'feedback': 'disturb-final-3'},
     'layers': {'initial_state': {'skill': 'bundled'},
                'interaction': {'environment_note': 'off', 'input_revision': 'once'},
                'feedback': {'feedback': 'disturb-final-3'}, 'agent': {}},
     'changes': {'input_revision': {'before': 'off', 'after': 'once', 'layer': 'interaction'},
                 'feedback': {'before': 'off', 'after': 'disturb-final-3', 'layer': 'feedback'}},
     'comparability': {'comparable_to_parent': True, 'breaking_dims': []}}
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import sys
from typing import Any

from ..spec.layers import LAYERS
from ..spec.schema import TaskSpec, VariantSpec


def _matches(actual: Any, expected: Any) -> bool:
    """判断实际取值 actual 是否命中约束模式（支持列表枚举、前缀通配如 'disturb*' 或精确匹配）。

    expected 有三种写法：
    - 列表（或元组、集合）：命中其中任意一项就算命中，如 _matches('observe', ['observe', 'sync']) 是 True；
    - 以 * 结尾的字符串：前缀匹配，actual 必须是字符串，如 _matches('disturb-final-3', 'disturb*') 是 True，_matches(3, '3*') 是 False；
    - 其他：相等比较。
    """
    if isinstance(expected, (list, tuple, set)):
        return any(_matches(actual, item) for item in expected)
    if isinstance(expected, str) and expected.endswith("*"):
        return isinstance(actual, str) and actual.startswith(expected[:-1])
    return actual == expected


def compose(
    spec: TaskSpec,
    selection: dict[str, Any] | None = None,
    *,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """补全参数并校验约束，返回 `{task_id, params, layers, changes, comparability}`（不写磁盘）。

    参数：
      - spec：题目的 Pydantic TaskSpec 定义。
      - selection：要覆写的维度键值对（未填维度用 spec.defaults 补齐）。
      - baseline：计算 changes 的对照参数字典；未传时默认以原题 spec.defaults 为基线。

    返回值的四个视图：
    - params：补全后的完整参数，每个维度都有值，顺序跟随清单里 defaults 的顺序；
    - layers：按四层归类，键固定是 initial_state / interaction / feedback / agent，没有参数的层是空字典；
    - changes：只列与 baseline 不同的维度 {维度名: {before, after, layer}}，与 baseline 相同的没有条目；
    - comparability：comparable_to_parent 是"改动里没有不可比维度"，breaking_dims 列出不可比的那些；
      题目里有维度声明了评分兼容等级时，再加 grading_compatibility。

    任何一步不过都抛 ValueError，消息可以直接显示给用户；例子见模块说明。
    """
    params = spec.normalize(selection or {})
    dims = spec.dimension_map

    # 1. 按 manifest 声明校验维度间的 requires（依赖）与 conflicts（互斥）。
    # 按 parameters 的顺序逐个维度检查，所以同时有几处冲突时，报出来的是清单里靠前的那个维度。
    for name, dim in dims.items():
        # 约束只从被改动的维度这一侧检查：取值还是默认值的维度，它声明的 requires / conflicts 不生效。
        # 所以 WorkBuddy 的 testing-medium-format_errors 里只改 legacy_suite_and_combinatorial_budget 一个维度（它自己声明的 conflicts 没被命中）可以通过，
          # 尽管对方维度声明了与它互斥。
        if params[name] == dim.default:
            continue
        for req_key, req_val in dim.requires.items():
            if req_key in params and not _matches(params[req_key], req_val):
                raise ValueError(f"组合冲突：{name}={params[name]!r} 要求 {req_key} 满足 {req_val!r}，当前为 {params[req_key]!r}")
        for conf_key, conf_val in dim.conflicts.items():
            if conf_key in params and _matches(params[conf_key], conf_val):
                raise ValueError(f"组合冲突：{name}={params[name]!r} 与 {conf_key}={params[conf_key]!r} 互斥")

    # 2. 按四层归类、计算相对 baseline 的差异，并推导评分是否仍同口径可比。
    base = baseline if baseline is not None else spec.defaults
    # 四层先都建出来：没有参数的层在结果里是一个空字典，界面可以按固定顺序展示。
    layers = {layer: {} for layer in LAYERS}
    for name, value in params.items():
        layers[dims[name].layer][name] = value

    changes = {
        key: {"before": base.get(key), "after": value, "layer": dims[key].layer}
        for key, value in params.items()
        if base.get(key) != value
    }
    breaking = [k for k in changes if not dims[k].comparable_to_parent]
    comparability: dict[str, Any] = {"comparable_to_parent": not breaking, "breaking_dims": breaking}
    # 若题目声明了 A/B/C 评分兼容等级，按改动维度的最严格等级（C > B > A）汇总。
    # 只有改动的维度参与：改动的维度都没有声明等级时记 'A'；整道题一个等级都没声明时，结果里没有这个键。
    if any(dim.grading_compatibility is not None for dim in dims.values()):
        order = {"A": 0, "B": 1, "C": 2}
        changed_compat = [dims[k].grading_compatibility for k in changes if dims[k].grading_compatibility]
        comparability["grading_compatibility"] = max(changed_compat, key=lambda c: order[c]) if changed_compat else "A"
    return {
        "task_id": spec.id,
        "params": params,
        "layers": layers,
        "changes": changes,
        "comparability": comparability,
    }


def load_variants(source: str | Path) -> list[VariantSpec]:
    """从 JSON/YAML 文件路径或标准输入（source='-'）加载 `list[VariantSpec]` 方案列表。

    文件内容必须是一个非空的列表，每一项是一条 VariantSpec（task_id / name / params / reason），例如
        [{"task_id": "econ-detrending-correlation", "name": "r2-mislead", "params": {"skill": "removed"},
          "reason": "去掉技能，看模型能否自己写出步骤"}]
    JSON 也交给 YAML 解析器（yaml.safe_load 兼容 JSON 的写法）。
    不是列表或列表为空时抛 ValueError（"方案内容应为非空 JSON/YAML 列表：…"）；某一项缺必填字段时 Pydantic 抛 ValidationError，它是 ValueError 的子类。
    读文件失败抛 OSError。
    """
    import yaml

    text = sys.stdin.read() if str(source) == "-" else Path(source).read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    if not isinstance(data, list) or not data:
        raise ValueError(f"方案内容应为非空 JSON/YAML 列表：{source}")
    return [VariantSpec.model_validate(item) for item in data]


def validate_plan(
    load_spec: Callable[[str], TaskSpec],
    variants: list[VariantSpec],
    *,
    task_id: str | None = None,
) -> list[dict[str, Any]]:
    """逐条校验 AI 或人工给出的方案列表，返回可直接预览或物化的组合列表。

    load_spec 按题号取 TaskSpec，由调用方传入，这样这里不必依赖 registry。
    每条方案用 item.task_id；命令行给了 task_id 时以它为准（单题批量）。
    两处都没有时抛 ValueError（"方案 'r2-mislead' 缺少 task_id，…"）。

    返回的每一项是 compose() 的结果，加上 variant（方案的 name）和 reason（方案给了理由的话）。
    之后物化时参数用 checked["params"]，分支名用 checked["variant"]，见 __main__.py 里 create --plan 的处理。
    只要有一条方案不合法，整份方案就不通过：compose 抛出的 ValueError 直接向上传。
    例：上面的单条方案在 validate_plan(load_spec, variants, task_id='econ-detrending-correlation') 下返回
        [{'task_id': ..., 'params': {...}, 'layers': {...}, 'comparability': {...},
          'changes': {'skill': {'before': 'bundled', 'after': 'removed', 'layer': 'initial_state'}},
          'variant': 'r2-mislead', 'reason': '去掉技能，看模型能否自己写出步骤'}]
    """
    results: list[dict[str, Any]] = []
    for item in variants:
        tid = task_id or item.task_id
        if not tid:
            raise ValueError(f"方案 {item.name!r} 缺少 task_id，请在条目或命令行中指定")
        checked = compose(load_spec(tid), item.params)
        checked["variant"] = item.name
        if item.reason:
            checked["reason"] = item.reason
        results.append(checked)
    return results
