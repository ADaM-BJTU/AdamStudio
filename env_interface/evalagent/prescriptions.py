"""处方与缺口报告的数据模型、格式校验，以及"诊断引用是否核实得了"的自动核对。

评估 Agent 的两步产出都是 JSON：
- 缺口报告（GapReport）：诊断阶段的结论，每个缺口要引用试次目录名和没通过的检查项；
- 处方（Prescription）：开方阶段的一条实验方案，说明改哪个环境部分、父环境是谁、预期是什么、什么结果算证伪。

核对（verify_citations）是"诊断可核实率"的来源：缺口报告里每一处引用，都要能在卷宗的证据包里找到同一个试次，
这个试次不能是零噪声的满分试次，并且所写的检查项在那个试次里确实没通过；做不到的引用算没核实。模型编造的失败项在这里会被挡下来。

例：一条引用是 {'trial': 'r3-c12-polluted__erGn4QZ', 'checks': ['mapping subclass with %% percent literal mishandled']}，
    证据包里这个试次的未通过项包含同名的一项，核对结果记为 True；
    若写成 ['mapping subclass mishandled']（少了中间几个字），记为 False，并在 note 里列出该试次真实的未通过项；
    若引用的是一个满分试次，只有 observation 里用引号抄出的原文能在该试次的轨迹里找到，才记为 True。

处方分四类（kind）：
- select：在已声明的取值里选一组参数，父环境是原题；
- chain：在已有分支上叠加，parent_branch_id 给出那个分支，params 是叠加后的完整参数；
- new_option：给一个既有维度加新取值，authoring 说明要实现什么；
- new_dimension：新建一个维度，authoring 说明要实现什么。
上游是 round.py；下游只依赖 pydantic。
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

Layer = Literal["initial_state", "interaction", "feedback"]
Kind = Literal["select", "chain", "new_option", "new_dimension"]
Category = Literal["behavior_gap", "grader_misjudgment", "prompt_ambiguity", "budget_exhaustion"]
# 预期方向：drop 是难臂比对照臂低（找能力缺口）；raise 是难臂比对照臂高（例：修正了评分误判之后，同一类实现应当得分更高）。
Direction = Literal["drop", "raise"]

# 环境编辑器的三个部分在清单里的层名：验证器就是反馈判分层。
PART_OF_LAYER = {"initial_state": "初始状态", "interaction": "交互", "feedback": "验证器"}
# 各类处方至少要带的字段之外，还允许出现的键；多出来的键原样保留在模型里，方便人读。
STRICT = ConfigDict(extra="allow", str_strip_whitespace=True)


class Citation(BaseModel):
    """一处证据引用：哪个试次、哪些没通过的检查项、看到了什么。"""

    model_config = STRICT

    trial: str = Field(..., min_length=1)
    checks: list[str] = Field(default_factory=list)
    observation: str = ""


class Gap(BaseModel):
    """一个缺口：类别、一句话结论、失败特征、证据引用、可复现次数。"""

    model_config = STRICT

    category: Category
    layer_hint: Layer | None = None
    summary: str = Field(..., min_length=1)
    root_cause_hypothesis: str = ""
    failure_signature: dict[str, Any] = Field(default_factory=dict)
    evidence: list[Citation] = Field(default_factory=list, min_length=1)
    reproducibility: dict[str, Any] = Field(default_factory=dict)
    mechanism_suggestions: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class GapReport(BaseModel):
    """一次诊断的完整结论。"""

    model_config = STRICT

    task_id: str
    parent: str = "base"
    summary: str = ""
    gaps: list[Gap] = Field(default_factory=list)
    notes: str = ""


class Authoring(BaseModel):
    """新取值或新维度的实现说明（由构建阶段的 Agent 落实成代码）。"""

    model_config = STRICT

    dimension: str = ""
    value: str = ""
    control_value: str = ""
    spec: str = Field(..., min_length=1)


class Expectation(BaseModel):
    """预期与证伪条件。"""

    model_config = STRICT

    effect: str = ""
    falsified_if: str = ""


class Control(BaseModel):
    """对照臂的参数；不给时对照就是父环境。"""

    model_config = STRICT

    params: dict[str, Any] = Field(default_factory=dict)
    name: str = ""


class Prescription(BaseModel):
    """一条环境处方。"""

    model_config = STRICT

    task_id: str = ""
    name: str = Field(..., pattern=r"^[a-z0-9][a-z0-9.-]{1,48}$")
    kind: Kind
    layer: Layer
    parent_branch_id: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    control: Control | None = None
    authoring: Authoring | None = None
    targets_gap: str = ""
    mechanism: str = ""
    expected: Expectation = Field(default_factory=Expectation)
    p_hit: float = Field(default=0.5, ge=0.0, le=1.0)
    direction: Direction = "drop"
    rationale: str = ""


class BehaviorQuote(BaseModel):
    """行为复核里的一处引文：哪个试次、轨迹里原样出现的哪句话。"""

    model_config = STRICT

    trial: str = Field(..., min_length=1)
    text: str = Field(..., min_length=1)


class BehaviorShift(BaseModel):
    """行为复核里的一条稳定差异。"""

    model_config = STRICT

    feature: str = Field(..., min_length=1)
    summary: str = Field(..., min_length=1)
    control_trials: list[str] = Field(default_factory=list)
    variant_trials: list[str] = Field(default_factory=list)
    quotes: list[BehaviorQuote] = Field(default_factory=list)


class BehaviorReport(BaseModel):
    """评估 Agent 比较两臂行为后的报告。"""

    model_config = STRICT

    shifts: list[BehaviorShift] = Field(default_factory=list)
    notes: str = ""


class PrescriptionSet(BaseModel):
    """一次开方的全部处方。"""

    model_config = STRICT

    task_id: str
    prescriptions: list[Prescription] = Field(default_factory=list)

    def resolve(self) -> list[Prescription]:
        """返回补齐了题号的处方：单条没写题号时用整份处方的题号。"""
        for item in self.prescriptions:
            if not item.task_id:
                item.task_id = self.task_id
        return self.prescriptions


def parse(model, data: Any):
    """把模型回复里的 JSON 按模型校验并返回实例；不合规时抛 ValueError，消息是第一处错误。"""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = exc.errors()
        first = errors[0]
        where = ".".join(str(p) for p in first.get("loc") or ())
        return _fail(f"{where or '根对象'}：{first.get('msg')}")


def _fail(message: str):
    raise ValueError(message)


def verify_citations(report: GapReport, packs: list[dict[str, Any]], texts=None) -> dict[str, Any]:
    """逐条核对缺口报告里的证据引用，返回 {verified, total, rate, details}。

    引用分两种，核对办法不同：
    - 引用失败或异常的试次：试次目录名在证据包里，所写的检查项都在该试次的未通过项里（一个都没写时只要试次存在就算）；
    - 引用零噪声的满分试次（只能当行为证据）：所写的检查项必须为空，并且 observation 里用引号抄出的原文
      至少有一处能在该试次的轨迹文本里找到。texts 给出轨迹文本（{试次名: 文本}，或一个按试次名取文本的函数）；不给时这类引用一律算没核实。
    例：报告有 3 处引用，其中 1 处的检查项名称抄错，返回 {'verified': 2, 'total': 3, 'rate': 0.6667, 'details': […]}。
    """
    by_trial = {p["trial"]: p for p in packs}
    details, verified = [], 0
    for gap in report.gaps:
        for citation in gap.evidence:
            pack = by_trial.get(citation.trial)
            if pack is None:
                details.append({"gap": gap.summary, "trial": citation.trial, "ok": False, "note": "卷宗里没有这个试次"})
                continue
            failed = set(evidence_failed(pack))
            outcome = pack.get("outcome") or {}
            clean_pass = outcome.get("reward") == 1.0 and not pack.get("noise")
            note = ""
            if not clean_pass:
                missing = [c for c in citation.checks if c not in failed]
                if missing:
                    note = ("这些检查项在该试次里不是未通过项：" + "；".join(missing)[:300]
                            + "。真实的未通过项：" + "；".join(sorted(failed))[:300])
            elif citation.checks:
                note = "这个试次零噪声且满分，所写的检查项都不是未通过项"
            elif texts is None:
                note = "满分试次只能当行为证据，但这次没有轨迹文本可核对引文"
            else:
                quotes = quoted_fragments(citation.observation)
                text = texts(citation.trial) if callable(texts) else texts.get(citation.trial, "")
                found = [q for q in quotes if normalize(q) in normalize(text or "")]
                if not quotes:
                    note = "满分试次只能当行为证据：observation 里要用引号原样抄录轨迹里的原文，才能核对"
                elif not found:
                    note = "observation 里用引号抄的原文，在这个试次的轨迹里找不到"
            if note:
                details.append({"gap": gap.summary, "trial": citation.trial, "ok": False, "note": note})
            else:
                verified += 1
                details.append({"gap": gap.summary, "trial": citation.trial, "ok": True, "note": ""})
    total = len(details)
    return {"verified": verified, "total": total, "rate": round(verified / total, 4) if total else 0.0, "details": details}


# 引号包住的片段：英文引号、中文引号、反引号都算，6 到 300 个字符，不跨行。
_QUOTE = re.compile(r"[\"'“‘`「]([^\"'”’`」\n]{6,300})[\"'”’`」]")


def quoted_fragments(text: str) -> list[str]:
    """取出一句话里被引号包住的片段。例：quoted_fragments("报错 'No module named pytest' 后放弃") 返回 ['No module named pytest']。"""
    return [m.group(1).strip() for m in _QUOTE.finditer(text or "")]


def normalize(text: str) -> str:
    """核对用的归一化：转小写，连续的空白压成一个空格。"""
    return re.sub(r"\s+", " ", text or "").strip().lower()


def verify_behavior_report(report: BehaviorReport, texts) -> list[dict[str, Any]]:
    """逐条核对行为复核报告里的引文，返回每条差异（带 verified 和 verified_quotes 两个标记）。

    texts 给出每个试次的轨迹文本（{试次名: 文本}，或按试次名取文本的函数）。
    一条差异算核实，要同时满足：它至少有一处引文能在所指试次的轨迹里原样找到；并且两臂都点名了试次（差异是"两臂之间"的）。
    例：一条差异有两处引文，其中一处抄错，返回的那一项是 {'verified': True, 'verified_quotes': 1, …}。
    """
    text_of = (lambda trial: texts(trial)) if callable(texts) else (lambda trial: (texts or {}).get(trial, ""))
    out = []
    for shift in report.shifts:
        found = 0
        for quote in shift.quotes:
            if normalize(quote.text) in normalize(text_of(quote.trial) or ""):
                found += 1
        item = shift.model_dump()
        item.update(verified=found > 0 and bool(shift.control_trials) and bool(shift.variant_trials), verified_quotes=found,
                    quotes_total=len(shift.quotes))
        out.append(item)
    return out


def evidence_failed(pack: dict[str, Any]) -> list[str]:
    """证据包里没通过的检查项名称。"""
    return [c["id"] for c in pack.get("checks") or [] if not c.get("passed")]


def check_single_layer(composed: dict[str, Any]) -> list[str]:
    """组合结果只改了一个环境部分时返回空列表，否则返回错误说明（零个或多个都算）。"""
    layers = sorted({info["layer"] for info in (composed.get("changes") or {}).values()})
    if len(layers) == 1:
        return []
    return [f"违反单层原则：改动了 {len(layers)} 个部分（{', '.join(PART_OF_LAYER.get(l, l) for l in layers)}）；每个分支只能改初始状态、交互、验证器之一"]
