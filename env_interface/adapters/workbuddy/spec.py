"""WorkBuddy 在统一协议 v1 之上扩展的数据模型：WorkBuddyTaskSpec、WorkBuddyDimension、LinkedMutation。

统一协议的 TaskSpec / Dimension（spec/schema.py）只描述"有哪些可修改的维度、取值范围是什么"，不知道维度怎么落到文件上。
WorkBuddy 的一道题靠题包 mutators.py 里的函数去改写题面、输入和判分文件，运行时还要知道它属于哪个分集、原题数据集在哪，所以这里补了这些字段。
它们都写在 task-packages/tasks/<task_id>/manifest.json 里，这个文件是手工维护的，写法与 WorkBuddyTaskSpec.to_manifest() 的输出一致。
以 office 题 channel-period-compare-L4-017 为例（… 和 [...] 处有省略）：

    {
      "id": "channel-period-compare-L4-017",
      "subset": "office",                               本文件扩展：所属分集，决定用哪个作业模板和 Docker
      "dataset_dir": "datasets/wb-bench-office-v1.0",   本文件扩展：上游只读数据集，相对 benchmarks/workbuddy
      "parameters": [{
        "name": "scale_and_weighted_rate_skew", "layer": "initial_state", "type": "select",
        "default": "default", "options": [...], "grading_compatibility": "C", "comparable_to_parent": false,
        "mutator": "mutators:mutate_scale_and_weighted_rate_skew",  本文件扩展：实现这个维度的函数
        "linked_mutations": [{  本文件扩展：联动改动的文字清单
          "target": "environment/workspace.tar.gz (input/*.xlsx)",
          "action": "生成 5000+ 行大额低佣/小额高佣偏斜流水"}, ...]
      }, ...],
      "runtime": {"source": "...", "workdir": "/workspace", "mutator_module": "mutators.py",
                  "oracle_module": "oracle.py", "tracked_files": [...],
                  "forbidden_leak_tokens": ["/tests/gold", "gold_answer.json", "/tests/grading"]}
    }

runtime 是统一协议已有的通用字典；WorkBuddy 专属的 mutator_module、oracle_module 等四项放在里面，由 WorkBuddyTaskSpec 的属性读出。
上游是 service.py（model_validate 读清单，generate() / acceptance() 用这些属性）和 adapter.py（load_spec 的返回类型）；下游只有统一协议的基类。
converter.py 从旧格式生成的也是这些对象。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...spec.layers import normalize_layer
from ...spec.schema import Dimension, TaskSpec

# WorkBuddy 的三个分集。
# 每个分集有自己的数据集 wb-bench-<subset>-v1.0、作业模板 configs/jobs/<subset>.yaml 和 Docker。
WorkBuddySubset = Literal["code", "office", "web"]


class LinkedMutation(BaseModel):
    """一条联动改动的说明：改某个维度时会连带改到的目标（target）和改法（action）。

    只是给人看的文字，装配时不执行；compose / preview 把它原样放进返回值，见 WorkBuddyService._enrich_view。
    例：{"target": "tests/gold/gold_answer.json", "action": "以总佣金/总GMV加权口径重算精确真值"}。
    """

    model_config = ConfigDict(frozen=True)

    target: str = Field(..., min_length=1, description="联动修改目标文件或运行时对象。")
    action: str = Field(..., min_length=1, description="具体修改动作描述。")


class WorkBuddyDimension(Dimension):
    """WorkBuddy 的维度：在统一 Dimension 上补两个字段。

    - mutator：实现这个维度的函数，写成 "<模块>:<函数名>"，如 "mutators:mutate_scale_and_weighted_rate_skew"。
      装配时只取冒号后面的函数名，到题包的 mutator 模块（WorkBuddyTaskSpec.mutator_module）里找并调用，见 layers._run_layer_mutators。
      mutator 为空串的维度不参与装配，只参与参数校验和记录。
    - linked_mutations：联动改动的文字清单，见 LinkedMutation。
    model_config 里的 extra="ignore" 表示清单里出现模型不认识的键时直接丢掉，不报错。
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    mutator: str = Field(default="", description="对应 mutators.py 中的函数定位（如 'mutators:mutate_xxx'）。")
    linked_mutations: list[LinkedMutation] = Field(
        default_factory=list,
        description="该维度生效时联动修改的文件与动作清单。",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_layer(cls, data: Any) -> Any:
        """加载前把 layer 字段归一化成四层名之一，返回处理后的数据。

        旧版 interface.yaml 里，judge_mode 这类维度的 layer 写的是 feedback_verification；normalize_layer 把它映射成 feedback，
          并拒绝四层之外的名字（抛 ValueError）。
        不在这一步归一化的话，pydantic 会直接拒绝这个旧层名。
        """
        if isinstance(data, dict) and "layer" in data and isinstance(data["layer"], str):
            out = dict(data)
            out["layer"] = normalize_layer(out["layer"])
            return out
        return data

    def option_description_map(self) -> dict[str, str]:
        """返回 {取值的字符串形式: 该取值的说明}，没有说明的取值不出现。

        WorkBuddyService._enrich_view 用它给选中的取值配说明。
        例：channel-period-compare-L4-017 的 scale_and_weighted_rate_skew 返回 {"default": "原题 ~1200 行均匀佣金率分布", "rows_5000_skewed_commission": "5000+ 行极端偏斜订单（……）"}。
        """
        return {str(opt.value): opt.description for opt in self.options if opt.description}


class WorkBuddyTaskSpec(TaskSpec):
    """WorkBuddy 的题目清单：在统一 TaskSpec 上补 subset、dataset_dir，并把 parameters 换成 WorkBuddyDimension。

    subset 只能是 code、office、web，原生运行器用它选作业模板 configs/jobs/<subset>.yaml；dataset_dir 指向上游只读数据集，
      原题目录是 <bench_dir>/<dataset_dir>/tasks/<id>。
    WorkBuddy 专属的其余信息（mutator_module、oracle_module、tracked_files、forbidden_leak_tokens）不设专门的字段，放在通用的 runtime 字典里，
      由下面的属性读出。
    model_config 里的 extra="allow" 表示清单里 runtime 之外的扩展键也原样保留。
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    subset: WorkBuddySubset = Field(..., description="所属 WorkBuddy 赛道：code | office | web。")
    dataset_dir: str = Field(..., min_length=1, description="上游只读数据集相对 benchmarks/workbuddy/ 的路径。")
    parameters: list[WorkBuddyDimension] = Field(default_factory=list, description="WorkBuddy 维度定义列表。")

    @property
    def mutator_module(self) -> str:
        """本题 mutator 脚本的文件名，相对题包目录；runtime 里没写时是 mutators.py。"""
        return str(self.runtime.get("mutator_module") or "mutators.py")

    @property
    def oracle_module(self) -> str | None:
        """本题 oracle 脚本的文件名，相对题包目录；runtime 里没写或为空时是 None，表示这道题没有 oracle 钩子。"""
        val = self.runtime.get("oracle_module")
        return str(val) if val else None

    @property
    def tracked_files(self) -> list[str]:
        """生成分支时逐个算哈希的文件，相对题目目录；空列表表示改用 service.DEFAULT_TRACKED_FILES。"""
        return [str(p) for p in (self.runtime.get("tracked_files") or [])]

    @property
    def forbidden_leak_tokens(self) -> list[str]:
        """防泄漏审计在本题额外禁止出现的字符串。

        审计时（workspace_io.audit_isolation）把它们与原生默认表 DEFAULT_FORBIDDEN_TOKENS 合并，
          在分支的 instruction.md 和 environment/workspace.tar.gz 里查找，命中即审计失败。
        例：channel-period-compare-L4-017 的清单是
        ["/tests/gold", "gold_answer.json", "/tests/grading"]。
        """
        return [str(t) for t in (self.runtime.get("forbidden_leak_tokens") or [])]

    def to_manifest(self) -> dict[str, Any]:
        """导出成写盘用的紧凑字典：先按 TaskSpec.to_manifest() 省略空值，再去掉每个维度里为空的 mutator 和 linked_mutations。

        例：channel-period-compare-L4-017 的 manifest.json 与这个方法的输出逐项相同，其中 comparable_to_parent 为 True 的维度不出现这个键。
        """
        data = super().to_manifest()
        for p in data.get("parameters", ()):
            for key in ("mutator", "linked_mutations"):
                if not p.get(key):
                    p.pop(key, None)
        return data
