"""统一环境接口的四层定义：initial_state / interaction / feedback / agent。

"四层参数"是从四个角度描述一道题：每个维度（spec.schema.Dimension）用 layer 字段声明自己属于哪一层。
- initial_state：初始环境——输入数据、题面、技能移除与验收终点裁剪；
- interaction：运行中的信息反馈（observe / sync / mislead）与中途换输入（revise / revise-late）；
- feedback：产出交付物后的容器外障碍机关（disturb*）；
- agent：智能体运行参数（opencode.json、权限、模型、agent_timeout_sec）。

上游是 spec.schema（维度的 layer 字段）、editor.compose（按层归类参数）和 layers/ 包（逐层装配分支）。
例：SkillsBench 的题目 econ-detrending-correlation 有四个维度，分属三层——skill（initial_state），
  environment_note 和 input_revision（interaction），feedback（feedback）。
compose() 结果里的 layers 按固定顺序列出四层，没有参数的层是空字典：

    {'initial_state': {'skill': 'bundled'},
     'interaction': {'environment_note': 'off', 'input_revision': 'off'},
     'feedback': {'feedback': 'off'}, 'agent': {}}
"""
from __future__ import annotations

from typing import Literal

# 四层的规范名字。
# manifest.json 的 layer 字段、compose 结果里 layers 的键，用的都是这四个字符串。
INITIAL_STATE = "initial_state"
INTERACTION = "interaction"
FEEDBACK = "feedback"
AGENT = "agent"

# 层名的类型标注，用在 Dimension.layer 这类字段上；Pydantic 据此拒绝四层以外的名字。
LayerName = Literal["initial_state", "interaction", "feedback", "agent"]
# 四层的固定顺序：compose 结果的 layers 字典按它列出四层。
LAYERS: tuple[LayerName, ...] = (INITIAL_STATE, INTERACTION, FEEDBACK, AGENT)

# 每层的中文说明。
# 本包里没有代码读它，只是随 spec 包一起导出。
LAYER_LABELS: dict[LayerName, str] = {
    INITIAL_STATE: "初始状态（输入数据、题面、技能与验收终点）",
    INTERACTION: "交互层（运行中的信息反馈、误导与中途换输入）",
    FEEDBACK: "反馈层（产出交付物后的环境响应与障碍机关）",
    AGENT: "Agent 层（模型、权限、opencode.json 配置与墙钟时限）",
}

# 历史层名到统一四层的规范映射。
# WorkBuddy 的旧清单把 judge_mode 这类维度的层名写成 feedback_verification，它的适配器在加载清单前经 normalize_layer 换成 feedback，
  # 否则 Pydantic 会直接拒绝这个旧层名。
LAYER_ALIASES: dict[str, LayerName] = {
    "feedback_verification": FEEDBACK,
}


def normalize_layer(name: str) -> LayerName:
    """将层名规范化为统一四层之一；支持子评测历史别名（如 feedback_verification → feedback）。

    例：normalize_layer('feedback_verification') 返回 'feedback'，normalize_layer('agent') 返回 'agent'；
    normalize_layer('context') 抛 ValueError("非法层名：'context'（可选：('initial_state', 'interaction', 'feedback', 'agent')）")。
    """
    mapped = LAYER_ALIASES.get(name, name)
    if mapped not in LAYERS:
        raise ValueError(f"非法层名：{name!r}（可选：{LAYERS}）")
    return mapped  # type: ignore[return-value]
