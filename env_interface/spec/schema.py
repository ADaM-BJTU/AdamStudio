"""统一协议 v1 的 Pydantic 模型：题目清单（TaskSpec）、方案条目（VariantSpec）和分支记录（BranchRecord）。

上游是 registry（load_spec、处理预设）、editor.compose（组合校验）、core.branch_service（写 branch.json）和各评测的适配器（读 manifest.json，
  必要时继承 TaskSpec 或 Dimension 加自己的字段）。

一道题的清单在磁盘上是 <项目根>/benchmarks/<评测>/task-packages/tasks/<题目 ID>/manifest.json。
以 SkillsBench 的 econ-detrending-correlation 为例（"..."处有省略）：

    {"id": "econ-detrending-correlation", "version": "1.0.0", "title": "去趋势后的消费与投资相关性",
     "difficulty": "medium", "category": "social-science", "description": "...",
     "defaults": {"skill": "bundled", "environment_note": "off", "input_revision": "off", "feedback": "off"},
     "parameters": [
       {"name": "skill", "label": "技能", "type": "select", "layer": "initial_state", "default": "bundled",
        "options": [{"value": "bundled", "label": "原题 · 1 个技能"},
                    {"value": "removed", "label": "移除 timeseries-detrending"}], "effect": "..."},
       {"name": "input_revision", "type": "select", "layer": "interaction", "default": "off",
        "requires": {"feedback": "disturb*"}, "options": [...]},
       ...],
     "presets": [{"id": "hard-final", "label": "终版加难：移除技能 + 乱报信息 + 静默修改 + 达标后触发机关",
                  "params": {"skill": "removed", "environment_note": "misleading", "input_revision": "once",
                             "feedback": "disturb-final-3"}, "question": "..."}],
     "constraints": ["verifier 的期望值 0.68885 写死，容差 0.001。", ...],
     "scoring": {"goals": {"full": []}, "rule": "4 项测试，全过才是 reward 1。"},
     "runtime": {"source": "...", "data_dir": "environment", "deliverable": "/root/answer.txt",
                 "watched": "/root/answer.txt"}}

四个概念的关系：
- 维度（Dimension）：一个可修改的条件，有类型、所属层、默认值和值域；
- 选项（Option）：select 型维度的一个候选值；
- 预设（Preset）：题目作者在清单里起好名字的一组参数，是静态的、随题目发布；
- 变体（variant）：一条方案（VariantSpec）——"哪道题、用什么参数、叫什么名字"，物化后就是一个分支。
  用预设生成分支时，预设的 params 展开后就是这次物化的 selection，分支名默认取预设 id。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .layers import LayerName

# 参数类型：select（离散选项）、integer/number（数值范围）、string、boolean
ParamType = Literal["select", "number", "integer", "string", "boolean"]
# 评分兼容等级：A 原 verifier 不变 | B 联动重算真值 | C 评分口径变更改动维度里最严格的等级会汇总到 compose 结果的 comparability.grading_compatibility（C > B > A），
  # 见 editor.compose。
GradingCompatibility = Literal["A", "B", "C"]


class Option(BaseModel):
    """select 型维度的单个候选取值。

    例：{'value': 'removed', 'label': '移除 timeseries-detrending'}。
    value 多数是字符串，也可以是整数：
    SkillsBench 的 ada-bathroom-plan-repair 里 agent_timeout_sec 的选项值是 2400 和 3600。
    extra="ignore"：清单里选项上的其他键不进模型。
    """
    model_config = ConfigDict(frozen=True, extra="ignore")

    value: Any = Field(..., description="实际参数值（如 'bundled'/'removed'、'off'/'misleading'、'disturb-final-3'）。")
    label: str = Field(default="", description="中文展示名；留空时默认取 str(value)。")
    description: str = Field(default="", description="该取值的补充行为说明。")

    @model_validator(mode="after")
    def _fill_label(self) -> Option:
        """label 留空时回退为选项值的字符串形式，如 Option(value=2400).label == '2400'。

        模型是 frozen 的，普通赋值会报错，所以用 object.__setattr__ 绕过冻结写入。
        """
        if not self.label:
            object.__setattr__(self, "label", str(self.value))
        return self


class Dimension(BaseModel):
    """单个可修改条件（维度）：类型、所属层、默认值、值域，以及与其他维度的依赖和互斥。

    selection 里写的每个键都是一个维度的 name。
    requires 和 conflicts 的值是"约束模式"：精确值、列表（命中其一），或带 * 的前缀，匹配规则见 editor.compose._matches。
    - requires：本维度被改动时，要求另一个维度必须满足的模式。
      例：econ-detrending-correlation 的 input_revision
      写了 requires={'feedback': 'disturb*'}——"中途换输入"必须和一个加障碍的 feedback 档位同用；
    - conflicts：本维度被改动时，另一个维度不得命中的模式。
      例：WorkBuddy 的 testing-medium-format_errors 里 whitebox_module_complexity 写了
      conflicts={'legacy_suite_and_combinatorial_budget': ['polluted_legacy_suite_and_coupled_bugs']}。
    约束只在维度的取值不等于 default 时才检查，见 editor.compose.compose。

    comparable_to_parent：改了这个维度之后，分支与原题的得分还能不能放在一起比。
    改了任务终点就不能比：
    ada-bathroom-plan-repair 的 goal 维度声明为 False，改它的 compose 结果里 breaking_dims 是 ['goal']。
    """
    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str = Field(..., min_length=1, description="维度唯一标识（如 skill / environment_note / input_revision / feedback / goal）。")
    layer: LayerName = Field(default="initial_state", description="所属层：initial_state | interaction | feedback | agent。")
    type: ParamType = Field(..., description="值类型：select | number | integer | string | boolean。")
    default: Any = Field(..., description="原题基线下的默认取值（如 'bundled' / 'off' / 'full' / 900）。")
    label: str = Field(default="", description="维度中文名；留空默认取 name。")
    effect: str = Field(default="", description="修改该维度后环境、输入或判分发生的具体变化。")
    options: list[Option] = Field(default_factory=list, description="type='select' 时的全部合法候选取值。")
    min: float | None = Field(default=None, description="数值类型允许的最小值（闭区间）。")
    max: float | None = Field(default=None, description="数值类型允许的最大值（闭区间）。")
    requires: dict[str, Any] = Field(default_factory=dict, description="前置依赖 `{维度名: 精确值 | 列表 | '前缀*'}`（如 {'feedback': 'disturb*'}）。")
    conflicts: dict[str, Any] = Field(default_factory=dict, description="互斥约束 `{维度名: 禁止模式}`（如 {'feedback': ['observe', 'sync']}）。")
    comparable_to_parent: bool = Field(default=True, description="修改后与父分支/原题是否同口径可比（改 goal 等为 False）。")
    grading_compatibility: GradingCompatibility | None = Field(default=None, description="可选评分兼容等级：A / B / C。")

    @model_validator(mode="after")
    def _fill_label(self) -> Dimension:
        """label 留空时回退为维度名，如 Dimension(name='goal', type='select', default='full').label == 'goal'。"""
        if not self.label:
            object.__setattr__(self, "label", self.name)
        return self

    def validate_value(self, value: Any) -> None:
        """校验给定取值是否符合本维度的类型与值域；不符时抛 ValueError，消息直接显示给用户。

        - select：值必须等于某个选项的 value，否则"非法条件：skill='gone'（可选：['bundled', 'removed']）"；
        - number / integer：必须是 int 或 float（bool 不算），integer 还必须是 int（5.0 不行）；min、max 是闭区间，超出时报"条件超出范围：…"；
        - string / boolean：类型必须相符，boolean 用 type(value) is bool 判断，0 和 1 不算布尔值。
        """
        if self.type == "select":
            allowed = [opt.value for opt in self.options]
            if value not in allowed:
                raise ValueError(f"非法条件：{self.name}={value!r}（可选：{allowed}）")
        elif self.type in ("number", "integer"):
            # 用 type(...) 而不是 isinstance：bool 是 int 的子类，True 不应被当成数值 1。
            if type(value) not in (int, float):
                raise ValueError(f"条件应为数值：{self.name}")
            if self.type == "integer" and type(value) is not int:
                raise ValueError(f"条件应为整数：{self.name}")
            if (self.min is not None and value < self.min) or (self.max is not None and value > self.max):
                raise ValueError(f"条件超出范围：{self.name}={value!r}（[{self.min}, {self.max}]）")
        elif self.type == "string" and not isinstance(value, str):
            raise ValueError(f"条件应为字符串：{self.name}")
        elif self.type == "boolean" and type(value) is not bool:
            raise ValueError(f"条件应为布尔值：{self.name}")


class Preset(BaseModel):
    """题目清单中的命名预设组合（如 original / no-skill / hard-final）。

    预设（preset）是题目作者推荐的一组参数：id 用于 `--preset <id>`，params 是相对 defaults 的覆写，question 说明这组参数想回答的问题。
    例：econ-detrending-correlation 的 no-skill 是
    {'id': 'no-skill', 'label': '移除技能', 'params': {'skill': 'removed'},
     'question': '没有现成的 hpfilter 用法时，模型能否自己把步骤写对？'}。
    预设是清单的静态部分；变体（VariantSpec）是调用时提交的一条方案，两者的 params 写法相同。
    """
    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str = Field(..., min_length=1, description="预设短 ID，用于 `--preset <id>`。")
    label: str = Field(default="", description="预设中文名称；留空默认取 id。")
    params: dict[str, Any] = Field(default_factory=dict, description="相对 defaults 覆写的维度键值对。")
    question: str = Field(default="", description="该预设对应的评测问题或研究假设。")

    @model_validator(mode="after")
    def _fill_label(self) -> Preset:
        """label 留空时回退为预设 id，如 Preset(id='hard-final').label == 'hard-final'。"""
        if not self.label:
            object.__setattr__(self, "label", self.id)
        return self


class TaskSpec(BaseModel):
    """单个任务包的统一协议对象（对应 manifest.json）。

    extra="allow"：评测可以在顶层加自己的字段，读回时不丢。
    Terminal-Bench 的清单带 run_defaults（预算解析要用），适配器的 describe() 还会加上 benchmark。
    评测有自己的校验时继承它：TerminalBenchTaskSpec 要求"只能在生成模式下选一个分支版本"，WorkBuddyTaskSpec 保留 WorkBuddy 的运行字段。
    frozen：校验后不能再改字段，要改就重新构造。

    defaults 与 parameters[*].default 是同一信息的两处写法，加载时双向补齐，见 _fill_defaults_before。
    """
    model_config = ConfigDict(frozen=True, extra="allow")

    id: str = Field(..., min_length=1, description="题目唯一 ID（如 'econ-detrending-correlation'）。")
    version: str = Field(default="1.0.0", description="任务包版本号。")
    title: str = Field(default="", description="题目中文标题；留空默认取 id。")
    difficulty: str = Field(default="", description="难度分级（easy / medium / hard）。")
    category: str = Field(default="", description="领域分类（如 social-science / natural-science）。")
    description: str = Field(default="", description="题目的目标任务、输入材料与交付物摘要。")
    defaults: dict[str, Any] = Field(default_factory=dict, description="各维度默认取值字典 `{维度名: 默认值}`。")
    parameters: list[Dimension] = Field(default_factory=list, description="全部可修改维度的 Dimension 列表。")
    presets: list[Preset] = Field(default_factory=list, description="推荐的命名预设组合列表。")
    constraints: list[str] = Field(default_factory=list, description="环境/判分不变量说明列表。")
    scoring: dict[str, Any] = Field(default_factory=dict, description="评分配置（如 goals 终点排除测试列表、rule 说明）。")
    runtime: dict[str, Any] = Field(default_factory=dict, description="运行时路径（source / workdir / data_dir / deliverable / watched）。")

    @model_validator(mode="before")
    @classmethod
    def _fill_defaults_before(cls, data: Any) -> Any:
        """加载前双向补齐 defaults 与 parameters[*].default，并填充缺省 title。

        清单里 defaults 是 {维度名: 默认值} 的汇总，每个维度自己也带一个 default。
        只写了一处时在这里补上另一处：
        维度没有 default 就取 defaults 里的；defaults 里没有这个维度就记下维度的 default。
        这样后面的代码可以假定两者一致：normalize() 用 defaults 的键判断"是不是已知维度"，editor.compose 用每个维度的 default 判断"这个维度有没有被改动"。
        title 缺省取 id。
        """
        if not isinstance(data, dict):
            return data
        out = dict(data)
        defaults = dict(out.get("defaults") or {})
        params = []
        for item in out.get("parameters") or ():
            p = dict(item) if isinstance(item, dict) else item
            if isinstance(p, dict):
                if "default" not in p and p.get("name") in defaults:
                    p["default"] = defaults[p["name"]]
                elif p.get("name") not in defaults and "default" in p:
                    defaults[p["name"]] = p["default"]
            params.append(p)
        out["defaults"], out["parameters"] = defaults, params
        out.setdefault("title", out.get("id", ""))
        return out

    @property
    def dimension_map(self) -> dict[str, Dimension]:
        """按维度名索引的字典视图 `{name: Dimension}`，如 spec.dimension_map['skill'].default == 'bundled'。"""
        return {dim.name: dim for dim in self.parameters}

    @property
    def preset_map(self) -> dict[str, Preset]:
        """按预设 ID 索引的字典视图 `{preset_id: Preset}`；registry._resolve_preset 用它查预设是否存在。"""
        return {preset.id: preset for preset in self.presets}

    def normalize(self, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """补齐默认值并校验所有维度的类型与值域。

        selection 里没给的维度取 defaults，给了的原样保留。
        两类错误，都是 ValueError：
        - 键不是 defaults 里的维度："未知条件：nope"；
        - 值不符合维度的值域：由 Dimension.validate_value 抛出，如"非法条件：skill='gone'（可选：[...]）"。
        例：econ-detrending-correlation 的 normalize({}) 返回
        {'skill': 'bundled', 'environment_note': 'off', 'input_revision': 'off', 'feedback': 'off'}。
        """
        chosen = selection or {}
        unknown = set(chosen) - self.defaults.keys()
        if unknown:
            raise ValueError("未知条件：" + ", ".join(sorted(unknown)))
        values = {**self.defaults, **chosen}
        for dim in self.parameters:
            dim.validate_value(values[dim.name])
        return values

    def to_manifest(self) -> dict[str, Any]:
        """导出为紧凑的 manifest.json 字典（省略空的可选字段）。

        model_dump() 会把所有字段都写出来（min、max、requires、conflicts 等为空也在内）。
        这里去掉空的 options / requires / conflicts / effect、取值为 True 的 comparable_to_parent（它是默认值）和选项上空的 description，
          得到与手写清单相同的形状；评测在顶层加的字段原样保留。
        用途：TaskPackage 用它保存一份清单副本，propose 把它放进给模型的提示词。
        """
        data = self.model_dump(exclude_none=True)
        for p in data["parameters"]:
            for key in ("options", "requires", "conflicts", "effect"):
                if not p.get(key):
                    p.pop(key, None)
            if p.get("comparable_to_parent") is True:
                p.pop("comparable_to_parent", None)
            for opt in p.get("options", ()):
                if not opt.get("description"):
                    opt.pop("description", None)
        return data


class VariantSpec(BaseModel):
    """单条分支构建方案（AI 自动配比、OpenCode 对话与人工批量创建的统一输入格式）。

    变体（variant）：一条"哪道题、用什么参数、叫什么名字"的方案，物化后就是一个分支。
    写法是一个字典：
        {"task_id": "<题号>", "name": "<变体后缀>", "params": {"<维度>": "<取值>"}, "reason": "<调配理由>"}
    例如 name='r2-mislead'、task_id='econ-detrending-correlation' 的方案物化后的分支名是 econ-detrending-correlation-r2-mislead。
    task_id 可以省略：单题的命令行（已给出 task_id）由 editor.validate_plan 补上，跨题的方案列表必须逐条写。
    extra="ignore"：方案里多出来的键不参与校验。
    """
    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str = Field(..., min_length=1, description="分支后缀短名（如 'r2-mislead'），物化后分支名为 `<task_id>-<name>`。")
    task_id: str | None = Field(default=None, description="目标题号；跨题方案必填，单题命令行可省略。")
    params: dict[str, Any] = Field(default_factory=dict, description="相对 defaults 覆写的维度键值对。")
    reason: str = Field(default="", description="选择该配比的设计理由或实验假设。")


class BranchRecord(BaseModel):
    """已生成分支的元数据快照（写入 branches/<branch-id>/branch.json）。

    由 core.branch_service.BranchService._build 在生成分支时构造，model_dump() 后写盘；各字段的形状见字段上的 description。
    例：WorkBuddy 的分支 reliability-hard-pipeline_reconnect-p6_pipeline_retry 的记录里，
      changes 是 {'p6_environment': {'before': 'default', 'after': 'branch', 'layer': 'interaction'}}，
      comparability 是 {'comparable_to_parent': False, 'breaking_dims': ['p6_environment'], 'grading_compatibility': 'C'}。

    extra="allow" 且不 frozen：磁盘上有不少旧格式的 branch.json——SkillsBench 和 Terminal-Bench 的记录没有 layers、comparability、recipe，
      changes 的每一项也没有 layer（只记 before / after），评测还可能加自己的字段（Terminal-Bench 有 revision、scoring）。
    读旧记录时这些键不在，调用方一律用 data.get(...) 取默认值，见 BranchService.branches。
    """
    model_config = ConfigDict(extra="allow")

    branch_id: str = Field(..., description="分支目录名（如 'econ-detrending-correlation-hard-final'）。")
    task_id: str = Field(..., description="所属上游题号。")
    path: str = Field(..., description="分支目录的宿主机绝对路径。")
    params: dict[str, Any] = Field(..., description="补齐默认值后的完整生效参数字典。")
    instruction: str = Field(..., description="最终写入题面的正文。")
    created_at: str = Field(..., description="分支生成时间（ISO 8601）。")
    parent_branch_id: str | None = Field(default=None, description="对照父分支 ID；None 表示以原题 defaults 为基线。")
    changes: dict[str, Any] = Field(default_factory=dict, description="相对基线的维度差异 `{维度名: {before, after, layer}}`。")
    layers: dict[str, dict[str, Any]] = Field(default_factory=dict, description="按四层归类后的参数视图。")
    comparability: dict[str, Any] = Field(default_factory=dict, description="可比性结论 `{comparable_to_parent, breaking_dims}`。")
    recipe: dict[str, Any] = Field(default_factory=dict, description="生成来源元数据（preset / variant / reason / source_jobs_dir）。")
    experiment: dict[str, Any] = Field(default_factory=dict, description="实验分组或批次标签。")
    facts: dict[str, Any] = Field(default_factory=dict, description="题目 generate() 返回的构建统计。")
