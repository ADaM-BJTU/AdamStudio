"""统一协议 v1 的数据模型：题目清单、四层定义、运行声明，以及分支记录的形状。

这个包把三样东西合成一个命名空间，外部统一写 from ..spec 或 from env_interface.spec 导入：
- layers：四层的名字、顺序和 normalize_layer；
- schema：题目清单（TaskSpec 及其 Option / Dimension / Preset）、方案条目（VariantSpec）、分支记录（BranchRecord）；
- runs：运行声明（RunProfile / ModelProfile / BudgetPolicy / Versions / HarnessVersion）。

同目录的 manifest.schema.json 是 TaskSpec 的 JSON Schema 导出（TaskSpec.model_json_schema() 的结果，另带一个
$schema 键）。上游是 registry、editor、core 和各评测的适配器；本包不导入它们中的任何一个。
"""
from .layers import (
    AGENT,
    FEEDBACK,
    INITIAL_STATE,
    INTERACTION,
    LAYERS,
    LAYER_ALIASES,
    LAYER_LABELS,
    LayerName,
    normalize_layer,
)
from .runs import BudgetPolicy, HarnessVersion, ModelProfile, RunProfile, Versions
from .schema import BranchRecord, Dimension, GradingCompatibility, Option, ParamType, Preset, TaskSpec, VariantSpec

__all__ = [
    "AGENT",
    "FEEDBACK",
    "INITIAL_STATE",
    "INTERACTION",
    "LAYERS",
    "LAYER_ALIASES",
    "LAYER_LABELS",
    "LayerName",
    "normalize_layer",
    "BudgetPolicy",
    "HarnessVersion",
    "ModelProfile",
    "RunProfile",
    "Versions",
    "BranchRecord",
    "Dimension",
    "GradingCompatibility",
    "Option",
    "ParamType",
    "Preset",
    "TaskSpec",
    "VariantSpec",
]
