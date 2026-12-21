"""统一协议 v1 的运行声明：评测能怎样运行（RunProfile / ModelProfile / BudgetPolicy），以及一次运行的生效预算。

上游是各评测适配器的 run_profiles()（在这里声明）和评测中心（env_studio/backend/evaluation/center.py，读声明、调 resolve_budget()）。
本模块不依赖任何评测：Terminal-Bench 的声明写在 adapters/terminal_bench/profiles.py，
  预算数值由同目录的 budgets.py 从评测的 config.acp.json、envscaler/shared/llm.yaml 和原题 task.toml 里取。

两层内容：
1. 声明（Pydantic 模型，除 HarnessVersion 外都是 extra="forbid"：多写一个字段就报错）：
       RunProfile（执行框架：accepts / versions / defaults / credentials / scopes / max_repeats ...）
       ├── ModelProfile（模型：credentials / budget）
       │     └── BudgetPolicy（defaults + sources + limits + efforts）
       └── Versions（key / baseline / items: HarnessVersion ...）
   没有声明的组合一律拒绝：评测中心只列 run_profiles() 返回的框架和模型，没有兜底。
2. resolve_budget(policy, manifest, overrides)：对一道题逐项算出生效预算、来源和上限，见该函数的说明。

预算（budget）指四个可以按题调整的量，键和中文名在 LABELS 里：timeout_sec（单题时限，
  秒）、output_tokens（输出上限）、context_window（上下文窗口）、reasoning_effort（推理强度）。
前三个是整数，有上下限；
推理强度是 efforts 列表里的一个字符串。

例：Terminal-Bench 的题目 nginx-request-logging，执行框架 rrsi-terminus2，模型 glm-5.3-flash-workbuddy，调用方不覆盖任何值。
resolve_budget() 算出的 values 与真实运行记录 output/task-packages/runs/ run-20261215T023058-490a0328/run.json 里 config 的预算四项一致：

    {'timeout_sec': 900, 'output_tokens': 32768, 'context_window': 131072, 'reasoning_effort': 'high'}
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: 评测自行决定执行方式时使用的框架标识。
#: RunProfile.harness 取它表示不启动任何执行框架，见 native_profile()。
NATIVE = "native"
#: 预算键 → 中文名。
#: 字典的顺序就是 resolve_budget 逐项处理的顺序，也是几个键里谁先报错的顺序。
LABELS = {"timeout_sec": "单题时限（秒）", "output_tokens": "输出上限", "context_window": "上下文窗口", "reasoning_effort": "推理强度"}


class BudgetPolicy(BaseModel):
    """执行框架向调用方开放的预算参数：哪些量可调、默认取多少、上下限是多少。

    这是声明里唯一带强制校验的模型（extra="forbid"，且每个默认值必须注明来源）：
    - defaults：{预算键: 默认值}。
      没有出现的键表示这个框架不支持设置它（DeepSeek Harness 就没有 context_window 和 reasoning_effort）；
    - sources：{预算键: 默认值的来源}，必须覆盖 defaults 的全部键，见 _every_default_has_a_source；
    - limits：{预算键: (下限, 上限)}，闭区间；推理强度没有数值范围，不在其中；
    - efforts：允许的推理强度，如 ['low', 'medium', 'high', 'xhigh']；不开放推理强度时是空列表。

    例：Terminal-Bench 的 rrsi-terminus2 × glm-5.3-flash-workbuddy 的策略是
        BudgetPolicy(
            defaults={'output_tokens': 32768, 'context_window': 131072, 'reasoning_effort': 'high'},
            sources={'output_tokens': '项目配置', 'context_window': '项目配置', 'reasoning_effort': '模型配置'},
            limits={'output_tokens': (256, 50000), 'timeout_sec': (60, 7200),
                    'context_window': (4096, 250000)},
            efforts=['low', 'medium', 'high', 'xhigh'])
    注意 defaults 里没有 timeout_sec：时限不取框架或模型的默认，每道题自己带（见 resolve_budget）。
    sources 的值是自由文本，Terminal-Bench 用的是"执行框架""项目配置""模型配置"。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    defaults: dict[str, int | str]
    sources: dict[str, str]
    limits: dict[str, tuple[int, int]]
    efforts: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _every_default_has_a_source(self) -> "BudgetPolicy":
        """校验"默认值必须注明来源"：defaults 里的每个键都要在 sources 里有一句说明。

        界面会把来源展示给用户（说明这个值是题目包给的还是项目配置给的），所以缺来源的默认值在构造时就拒绝：
        BudgetPolicy(defaults={'timeout_sec': 900}, sources={}, limits={}) 报"预算默认值缺少来源说明：timeout_sec"。
        """
        if missing := self.defaults.keys() - self.sources.keys():
            raise ValueError(f"预算默认值缺少来源说明：{'、'.join(sorted(missing))}")
        return self


class ModelProfile(BaseModel):
    """执行框架下可选的一个模型。

    id 是模型标识，调用方在 run(config) 的 model 里写它。
    credentials 是启动这个模型前必须存在的环境变量名（只记名字，值在运行时从环境取）。
    budget 是这个模型的预算策略；没有 budget 表示没有可调的预算。
    例：ModelProfile(id='glm-5.3-flash-workbuddy', label='GLM 5.3 Flash', credentials=[...], budget=<上面的策略>)。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    #: 展示名；未声明时即标识。
    label: str = ""
    credentials: list[str] = Field(default_factory=list)
    budget: BudgetPolicy | None = None

    @model_validator(mode="before")
    @classmethod
    def _label_is_id_unless_declared(cls, data: Any) -> Any:
        """label 未声明或为空时取 id，如 ModelProfile(id='deepseek-v4.1-flash-ark1').label 就是这个 id。

        在 mode="before" 里改输入字典，而不是在校验之后赋值：模型是 frozen 的，这样不必绕过冻结。
        """
        if isinstance(data, dict) and not data.get("label"):
            data = {**data, "label": data.get("id")}
        return data


class HarnessVersion(BaseModel):
    """执行框架的一个已登记版本；评测可附加自己的校验字段。

    commit 是版本的唯一标识（执行框架源码的提交号），label 是展示名。
    extra="allow"：评测可以加自己的字段，Terminal-Bench 的 RRSI 版本另带 tree 和 sha256；运行记录里的 snapshot 就是这个对象的转储。
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    commit: str
    label: str


class Versions(BaseModel):
    """框架版本的来源：承载它的运行参数名、默认基线和可选清单。

    key 是 run(config) 里用来选版本的参数名（Terminal-Bench 的 RRSI 是 'harness_revision'），baseline 是不指定时用的版本 commit，
      items 是可选的全部版本。
    调用方给的值按 commit 前缀匹配，见 RunProfile.version。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    baseline: str
    items: list[HarnessVersion] = Field(default_factory=list)


class RunProfile(BaseModel):
    """一个评测用某个执行框架运行时对外声明的一切。

    - harness / label：执行框架的标识和展示名，取自 harnesses.profile("<名字>")；
    - models：可选的模型，至少一个；评测中心在 harness、model 留空时取第一个；
    - accepts：run(config) 接受的参数名（预算参数和 dry_run 之外）。
      Terminal-Bench 的三个框架都是 ('harness', 'model', 'repeats', 'harness_revision', 'compaction')；
    - versions：可选的版本清单，不声明就不接受版本参数；
    - defaults：该框架恒定或默认的运行参数，例如 Codex ACP 的 {'compaction': False}；
    - credentials：启动前必须存在的环境变量名（如 'TB21_API_KEY'），和模型自己的合起来见 required_env；
    - scopes / max_repeats / max_concurrency：见各自字段上的说明。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    harness: str
    #: 展示名；未声明时即标识。
    label: str = ""
    models: list[ModelProfile] = Field(min_length=1)
    #: run(config) 接受的参数名，dry_run 与预算参数除外。
    accepts: tuple[str, ...] = ()
    versions: Versions | None = None
    #: 该框架恒定或默认的运行参数，例如关闭上下文压缩、基线版本。
    defaults: dict[str, Any] = Field(default_factory=dict)
    #: 启动前必须存在的环境变量名。
    credentials: list[str] = Field(default_factory=list)
    #: 评测中心可选的对照范围：'original' 仅原题、'branch' 仅分支、'both' 两者都有。
    scopes: tuple[str, ...] = ("branch",)
    #: 每道题最多重复几次、最多同时占几个并发槽位；None 表示不设上限。
    max_repeats: int | None = None
    max_concurrency: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _label_is_id_unless_declared(cls, data: Any) -> Any:
        """label 未声明或为空时取 harness，做法与 ModelProfile 相同。"""
        if isinstance(data, dict) and not data.get("label"):
            data = {**data, "label": data.get("harness")}
        return data

    def model(self, model_id: str) -> ModelProfile:
        """按标识取模型；不属于本框架时报错。

        例：rrsi-terminus2 的声明里 model('glm-5.3-flash-workbuddy') 返回第一个 ModelProfile；
        model('gpt-6.2-sol') 报 ValueError("RRSI · Terminus-2不支持模型 gpt-6.2-sol")——这个模型只登记在 codex-acp 下，换一个框架就不认。
        """
        for item in self.models:
            if item.id == model_id:
                return item
        raise ValueError(f"{self.label}不支持模型 {model_id}")

    def version(self, revision: str) -> HarnessVersion:
        """按标识前缀取框架版本；不存在或不唯一时报错。

        revision 按 commit 的前缀匹配，写全或只写前几位都行。
        例：rrsi-terminus2 的 version('be50316e') 返回 HarnessVersion(commit='be50316e1db05914068a973f322770ef08ed7ba1', label='H0 · Baseline', ...)。
        没有版本清单的框架报"<label>不接受版本参数"；前缀对不上、或对上不止一个时报"<label>没有唯一的版本 …"。
        """
        if self.versions is None:
            raise ValueError(f"{self.label}不接受版本参数")
        found = [item for item in self.versions.items if item.commit.startswith(revision)]
        if len(found) != 1:
            raise ValueError(f"{self.label}没有唯一的版本 {revision}，请重新选择")
        return found[0]

    def required_env(self, model_id: str) -> list[str]:
        """本框架用该模型启动前必须存在的环境变量名：框架自己的 credentials 加上模型的。

        评测中心生成计划时逐个检查这些环境变量有没有设置，缺的列进计划的 missing。
        例：Terminal-Bench 的 deepseek-harness 返回 ['TB21_API_KEY']。
        """
        return self.credentials + self.model(model_id).credentials


def native_profile(credentials: Sequence[str], *, model: str | None = None) -> RunProfile:
    """沿用评测自身的作业模板：调用方不替它选模型，每道题只运行一次。
    model 仅用于展示实际使用的模型。

    "原生执行框架"不是一个真实的执行框架（harness=NATIVE）：它表示这个评测按自己的作业模板跑，模型、预算、凭据都在评测的配置里定好了。
    调用方只能提交或 dry_run，不能挑框架、模型、版本，也不能改预算（没有 budget，accepts 也是空的）。
    SkillsBench、WorkBuddy 和标准文本题都用它声明。

    credentials 是启动前必须存在的环境变量名，如 SkillsBench 的 ['CLI_PROXY_API_KEY']。
    model 传入时只拼进模型的展示名：WorkBuddy 传项目配置里的求解模型，展示名是"沿用评测配置 · <模型标识>"。
    返回的声明固定为 scopes=('branch',)、max_repeats=1（每道题只跑一次）。
    """
    label = "沿用评测配置" if model is None else f"沿用评测配置 · {model}"
    return RunProfile(
        harness=NATIVE,
        label="原生执行框架",
        models=[ModelProfile(id=NATIVE, label=label)],
        credentials=list(credentials),
        max_repeats=1,
    )


def resolve_budget(policy: BudgetPolicy, manifest: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """逐项确定生效预算：自定义 > 题目包 run_defaults > 原题 native_run > 策略默认；显式上限始终生效。

    参数：
    - policy：所选模型的 BudgetPolicy；
    - manifest：这道题的清单字典，用到三个可选的顶层字段：run_defaults（题目包给的预算）、run_limits（题目包给的上限）、native_run（原题自己的运行参数，
        Terminal-Bench 是原题 task.toml 的 agent 段）；
    - overrides：调用方在 run(config) 里给的预算值，即"自定义"。
    返回 {'values': 生效值, 'sources': 每一项的来源, 'limits': 最终生效的 [下限, 上限]}；推理强度没有 limits。

    取值：对 LABELS 的四个键各做一次，
      先命中的生效——overrides（来源"自定义"）、run_defaults（"题目包"）、native_run（"原题"）、policy.defaults（来源记 policy.sources 里的说明）。
    四处在 policy 里都没有的键，只有 timeout_sec 会报"缺少<名称>默认配置"；其余的键没有策略默认值就表示框架不支持它，
      此时只要有人想设置（overrides、run_defaults、run_limits 任一处出现）就报"当前执行框架不支持设置<名称>"。

    上限：从 policy.limits 起步；run_limits 里有同一个键时把上限收到它给的值（只收紧，不放宽）；timeout_sec 的上限还不超过 native_run.timeout_sec。
    超限时的两种处理：
    - 非自定义的值超过上限 → 截到上限，来源改记"题包或原题上限"（timeout_sec，或 run_limits 里有这个键）或"模型或框架上限"。
      低于下限不抬升，照样报错；
    - 自定义值越界 → 报错，不替用户改数。
    生效值必须是 int：写成 32768.0 的自定义值、900.5 这样的原题时限都报"…应为 N 至 M 之间的整数"。

    推理强度没有数值范围，只在 policy.efforts 里选：框架不开放它时，任何一处给出都报"当前执行框架不支持设置推理强度"；框架开放它时，自定义值必须在 efforts 里，
      否则报"当前执行框架不支持该推理强度"。
    另有一条独立检查：output_tokens 必须小于 context_window。

    例：Terminal-Bench 的题目 nginx-request-logging，执行框架 rrsi-terminus2，模型 glm-5.3-flash-workbuddy。
    清单里 run_defaults = {'timeout_sec': 900}，没有 run_limits，native_run = {'timeout_sec': 900.0}；
    策略见 BudgetPolicy 的例。
    overrides = {} 时返回

        {'values': {'timeout_sec': 900, 'output_tokens': 32768, 'context_window': 131072,
                    'reasoning_effort': 'high'},
         'sources': {'timeout_sec': '题目包', 'output_tokens': '项目配置', 'context_window': '项目配置',
                     'reasoning_effort': '模型配置'},
         'limits': {'output_tokens': [256, 50000], 'timeout_sec': [60, 900],
                    'context_window': [4096, 250000]}}

    timeout_sec 取题目包的 900 而不是原题的 900.0（题目包优先），上限由策略的 7200 收到原题时限 900。
    同一道题的几种变化：
      overrides = {'timeout_sec': 600}     → 600，来源"自定义"
      overrides = {'timeout_sec': 3600}    → ValueError("单题时限（秒）应为 60 至 900 之间的整数")
      清单去掉 run_defaults                → 900，来源"原题"（900.0 转成整数）
      run_defaults = {'timeout_sec': 3000} → 900，来源"题包或原题上限"（非自定义值被截到上限）
      换成 deepseek-harness 的模型，overrides = {'reasoning_effort': 'high'}
                                           → ValueError("当前执行框架不支持设置推理强度")
    """
    defaults = manifest.get("run_defaults") or {}
    caps = manifest.get("run_limits") or {}
    native = manifest.get("native_run") or {}
    values, sources = {}, {}
    # ranges 是最终生效的上下限：从策略的 limits 起步，再用题目包的 run_limits 收紧上限。
    ranges = {key: list(bounds) for key, bounds in policy.limits.items()}
    for key in ranges:
        # 只收紧、不放宽：run_limits 给的上限比策略的大时不采用，所以取两者较小的。
        if key in caps:
            ranges[key][1] = min(ranges[key][1], caps[key])
    # 官方对照不得超过题目的原生时限。
    if "timeout_sec" in ranges and type(native.get("timeout_sec")) in (int, float):
        ranges["timeout_sec"][1] = min(ranges["timeout_sec"][1], int(native["timeout_sec"]))
    for key in LABELS:
        # timeout_sec 一定来自题目，没有策略默认值也要继续往下取。
        # 其余的键没有策略默认值就表示框架不支持它：
        # 这时如果有人想设置（overrides、run_defaults、run_limits 任一处出现），报错，而不是悄悄忽略。
        if key != "timeout_sec" and key not in policy.defaults:
            if key in overrides or key in defaults or key in caps:
                raise ValueError(f"当前执行框架不支持设置{LABELS[key]}")
            continue
        if key in overrides:
            value, source = overrides[key], "自定义"
        elif key in defaults:
            value, source = defaults[key], "题目包"
        elif key in native:
            value, source = native[key], "原题"
            # 原题的时限常写成浮点数（Terminal-Bench 的 task.toml 解析出来是 900.0）；整数化的值才能过整数校验。
            if isinstance(value, float) and value.is_integer():
                value = int(value)
        elif key in policy.defaults:
            value, source = policy.defaults[key], policy.sources[key]
        else:
            raise ValueError(f"缺少{LABELS[key]}默认配置")
        if key in ranges:
            low, high = ranges[key]
            # 非自定义值超过上限时截到上限，并把来源改成"上限"：界面据此说明这个值为什么比题目包给的小。
            # 自定义值不截断，交给下面的范围校验报错。
            if source != "自定义" and type(value) is int and value > high:
                value, source = high, "题包或原题上限" if key in caps or key == "timeout_sec" else "模型或框架上限"
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{LABELS[key]}应为 {low:,} 至 {high:,} 之间的整数")
        elif value not in policy.efforts:
            # 没有数值范围的键（推理强度）只认 efforts 列表。
            raise ValueError("当前执行框架不支持该推理强度")
        values[key], sources[key] = value, source
    # 输出上限不小于上下文窗口时，模型没有空间放输入，整组预算拒绝。
    if "context_window" in values and values["output_tokens"] >= values["context_window"]:
        raise ValueError("输出上限必须小于上下文窗口")
    return dict(values=values, sources=sources, limits=ranges)
