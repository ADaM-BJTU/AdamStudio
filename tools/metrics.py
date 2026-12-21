"""跨评测、跨 Harness 的统一效率指标协议、采集、计价、聚合与验收门禁。

"效率指标"指一道题的一次原生试次消耗了多少 token、折合多少美元、发起了多少次工具调用。
各执行框架记录用量的格式不同（DeepSeek 写 zstd 压缩的会话日志，Codex 写 rollout 或 context 事件流，OpenCode 写逐步事件或 result.json 里的汇总字段），
  本模块把它们归一成同一份记录，写在试次目录下的 metrics.json 里，上层只读它。

以 terminal-bench-2.1 的试次为例，路径相对该评测的 output/：
output/workbuddy-full-current-v21-20261213T134500Z/runs/run-20261213T140312-1029361e/native/
fix-code-vulnerability__jGid97s。对它运行 extract_trial() 得到的记录（record_trial() 把它写成 metrics.json）是：

    {"schema": "trial-metrics-v1", "harness": "deepseek-harness", "model": "glm-5.3-flash-workbuddy",
     "uncached_input_tokens": 19121, "cache_read_tokens": 39296, "cache_write_tokens": 0,
     "output_tokens": 1311, "reasoning_tokens": 0, "total_tokens": 59728, "tool_calls": 10, "steps": 16,
     "cost_usd": 0.004703, "pricing_matched": "glm-5.3-flash", "source": "dsh_session_zstd"}

四项 token（未命中缓存的输入、缓存读、缓存写、计费输出）互不重叠，total_tokens 是它们的和。
cost_usd 按 configs/pricing.yaml 的单价乘以这四项得到；单价表里找不到模型时它是 null，不是 0。

数据流：extract_trial() 用 detect_meta() 认出 harness，交给 COLLECTORS 里对应的采集器得到原始用量 RawUsage，
  再由 TrialMetrics.from_raw() 归一化并计价。
COLLECTORS 里内置框架的采集器写在本文件；其余的（例：某个评测自带运行器的采集器）一个框架一个文件放在 tools/collectors/ 下，
  导入本模块时自动加载、运行中新增或改动的也会跟上（sync_collectors），接入时不用改本文件——本文件随版本更新，带着本地改动就会和更新冲突。
有的运行器不给每个试次建目录，而是把一次运行的全部试次写进同一个文件（例：τ-bench 2 把一次运行的全部模拟写进 native/results.json）。
  这时评测的 worker 在运行结束时为每个试次建一个目录，里面放一份指回原生文件的 trial.json，再对它调用 record_trial()。
  例：τ² 的一次运行在 output/runs/<run_id>/ 下：

    native/results.json                        全部模拟，对话都在这里，不复制
    native/trials/TAU-C05-trial-0/
    ├── trial.json     {"runner": "tau2", "model": "<模型>", "results": "../../results.json", "simulation": "<simulation 的 id>", "index": 0, "trial": "TAU-C05-trial-0", …}
    └── metrics.json   trial-metrics-v1

record_trial() 写盘，read_trial() 和 summarize_batch() 读回，verify_trial() 是接入新 harness 时的验收门禁。
接入步骤见 .opencode/skills/metrics-onboarding/SKILL.md。

用法：
    python3 -B -m tools.metrics record <trial_dir> [--harness H] [--model M]
    python3 -B -m tools.metrics verify <trial_dir> [--harness H] [--model M]
    python3 -B -m tools.metrics summarize <batch_dir> [--compute-missing]
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from typing import Any, Callable, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, model_validator
import yaml

from tools.records import write_json

if __name__ == "__main__":
    # python -m tools.metrics 运行时本模块的名字是 __main__；tools/collectors/ 里的采集器写的是 from tools.metrics import …。
    # 让 tools.metrics 也指向本模块，同一个文件才不会被导入成两份（否则 RawUsage 会变成两个不同的类）。
    sys.modules.setdefault("tools.metrics", sys.modules[__name__])

REPO_ROOT = Path(__file__).resolve().parent.parent
PRICING_PATH = REPO_ROOT / "configs" / "pricing.yaml"
#: pricing.yaml 旁边的本机单价表：叠在 pricing.yaml 之上，不进 Git（见 PricingTable.load）。
LOCAL_PRICING_NAME = "pricing.local.yaml"
#: 一个框架一个文件的采集器放在这里（见 sync_collectors）。
COLLECTOR_FOLDER = Path(__file__).resolve().parent / "collectors"
SCHEMA_VERSION = "trial-metrics-v1"


# ---------------------------------------------------------------------------
# Pydantic v2 模型定义（Pricing / RawUsage / TrialMetrics / VerifyReport / BatchEfficiency）
# ---------------------------------------------------------------------------

class ModelRate(BaseModel):
    """单个模型的美元单价（USD / 1M tokens）。

    例：configs/pricing.yaml 里的 glm-5.3-flash 是 input=0.15、cache_read=0.03、cache_write=0.0、output=0.5。
    """
    model_config = ConfigDict(frozen=True, extra="ignore")

    input: float = Field(default=0.0, ge=0.0, description="未命中缓存的输入 token 单价。")
    cache_read: float = Field(default=0.0, ge=0.0, description="缓存读取 token 单价。")
    cache_write: float = Field(default=0.0, ge=0.0, description="缓存写入 token 单价。")
    output: float = Field(default=0.0, ge=0.0, description="输出 token 单价（含 reasoning / thought）。")

    def cost_usd(self, uncached_input: int, cache_read: int, cache_write: int, output: int) -> float:
        """按四项正交 token 数计算单次美元成本：各项 token 数乘以对应单价后求和，再除以 1,000,000；保留 6 位小数。

        例：按 glm-5.3-flash 的单价，cost_usd(19121, 39296, 0, 1311) 是 0.004703（取整前是 0.00470253）。
        """
        usd = (
            uncached_input * self.input
            + cache_read * self.cache_read
            + cache_write * self.cache_write
            + output * self.output
        ) / 1_000_000.0
        return round(usd, 6)


class PricingTable(BaseModel):
    """对应 configs/pricing.yaml 的模型单价表。

    表里有两段：models 是精确匹配，prefixes 是前缀匹配。
    currency 和 unit 两个键限定了写法的单位：货币必须是 USD，单价必须是每 100 万 token 的价格，别的写法通不过校验。
    本机的别名单价另写在 pricing.local.yaml 里，load() 加载 pricing.yaml 时叠在上面（见 overlay）。
    """
    model_config = ConfigDict(frozen=True, extra="ignore")

    currency: Literal["USD"] = Field(default="USD", description="计价货币。")
    unit: Literal["per_1m_tokens"] = Field(default="per_1m_tokens", description="计价单位。")
    models: dict[str, ModelRate] = Field(default_factory=dict, description="模型精确单价映射。")
    prefixes: dict[str, ModelRate] = Field(default_factory=dict, description="模型最长前缀单价映射。")

    @classmethod
    def load(cls, path: Path = PRICING_PATH) -> PricingTable:
        """加载并校验单价表；文件不存在时返回空表。

        空表意味着所有模型都匹配不到单价：记录里的 cost_usd 和 pricing_matched 全部是 null，verify_trial() 的 pricing_hit 检查因此不通过。
        path 旁边有一份本机单价表（pricing.yaml 旁边是 pricing.local.yaml）时叠在它之上，见 overlay()。
        """
        if not path.is_file():
            return cls()
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        table = cls.model_validate(raw)
        local = path.with_name(LOCAL_PRICING_NAME)
        return table.overlay(local) if local.is_file() else table

    def overlay(self, path: Path) -> PricingTable:
        """把另一份单价表叠在这一份之上：models、prefixes 里同名的条目以那一份为准，其余保持不变。

        给本机单价表用：模型是只在这台机器的网关上有的别名时，单价写进 configs/pricing.local.yaml（不进 Git，随版本更新不会被改动），
        不用去改 configs/pricing.yaml。两份的写法相同，货币和单位以这一份为准。
        那一份读不了、写法不对时抛 ValueError，消息里带着文件名。
        例：pricing.yaml 的 models 里只有 deepseek-flash，pricing.local.yaml 的 models 里是 ds 时，叠完后 match('ds') 命中 ds。
        """
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ValueError(f"{path} 读不了：{exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError(f"{path} 的写法不对：最外层应是 models、prefixes 两组")
        try:
            other = type(self).model_validate({**raw, "currency": self.currency, "unit": self.unit})
        except ValidationError as exc:
            detail = "；".join(f"{'.'.join(str(part) for part in error['loc'])}：{error['msg']}" for error in exc.errors()[:3])
            raise ValueError(f"{path} 的写法不对：{detail}") from exc
        return self.model_copy(update={"models": {**self.models, **other.models}, "prefixes": {**self.prefixes, **other.prefixes}})

    def match(self, model: str | None) -> tuple[str | None, ModelRate | None]:
        """给模型名找单价，顺序是精确项优先、最长前缀次之；返回 (命中的条目键名, 单价)，没命中返回 (None, None)。

        model 先经 _clean_model_name() 处理。
        例：
        - match('glm-5.3-flash-workbuddy') → ('glm-5.3-flash', …)：它同时以 glm-5.3 和 glm-5.3-flash 开头，取更长的；
        - match('glm-5.3-flashx-pro') → ('glm-5.3-flashx', …)；
        - match('unknown-model')、match(None) → (None, None)。
        """
        name = _clean_model_name(model)
        if not name:
            return None, None
        if name in self.models:
            return name, self.models[name]
        matched = [prefix for prefix in self.prefixes if name.startswith(prefix)]
        if matched:
            best = max(matched, key=len)
            return best, self.prefixes[best]
        return None, None


class RawUsage(BaseModel):
    """单个 Harness 采集器产出的原始用量，以及两个说明原始口径的开关。

    两个开关只如实描述采集源怎么记账，换算在 TrialMetrics.from_raw() 里做：
    - input_includes_cached：input_tokens 是否已经包含缓存读写的 token。
      Codex 的用量是，DeepSeek 与 OpenCode 的不是；
    - output_includes_reasoning：output_tokens 是否已经包含思考 token。
      DeepSeek 和 Codex 是，OpenCode 不是。

    raw_total_tokens 是原始日志自己记录的总数，只用来在 verify_trial() 里核对归一化后的 total_tokens 与它是否一致。
    """
    model_config = ConfigDict(frozen=True, extra="ignore")

    source: str = Field(..., min_length=1, description="采集来源标识（如 dsh_session_zstd / codex_rollout / opencode_jsonl）。")
    input_tokens: int = Field(default=0, ge=0, description="原始输入 token 数。")
    cache_read_tokens: int = Field(default=0, ge=0, description="缓存读取 token 数。")
    cache_write_tokens: int = Field(default=0, ge=0, description="缓存写入 token 数。")
    output_tokens: int = Field(default=0, ge=0, description="原始输出 token 数。")
    reasoning_tokens: int = Field(default=0, ge=0, description="思考/推理 token 数（用于透明展示或补齐计费输出）。")
    tool_calls: int = Field(default=0, ge=0, description="唯一 tool_call_id 计数的工具调用次数。")
    steps: int = Field(default=0, ge=0, description="交互步骤数。")
    input_includes_cached: bool = Field(..., description="input_tokens 是否已包含 cached tokens。")
    output_includes_reasoning: bool = Field(..., description="output_tokens 是否已包含 reasoning tokens。")
    raw_total_tokens: int | None = Field(default=None, ge=0, description="原始日志记录的总 token 数，用于守恒核对。")


class TrialMetrics(BaseModel):
    """单题统一效率指标（写入 <trial_dir>/metrics.json，上层唯一消费对象）。

    各字段的含义见它们的 description。
    三点容易误解：
    - 文件里的协议版本键名是 schema（写出时用的别名），读的时候 schema 和 schema_version 都认；
    - output_tokens 是计费的输出，已经包含 reasoning_tokens；reasoning_tokens 只说明其中有多少属于思考；
    - total_tokens 是四项之和：uncached_input_tokens + cache_read_tokens + cache_write_tokens + output_tokens。
    """
    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    schema_version: str = Field(
        default=SCHEMA_VERSION,
        validation_alias=AliasChoices("schema", "schema_version"),
        serialization_alias="schema",
        description="协议版本。",
    )
    harness: str = Field(..., min_length=1, description="归一化后的 Harness 标识。")
    model: str | None = Field(default=None, description="实际计费模型名。")
    uncached_input_tokens: int = Field(..., ge=0, description="未命中缓存的输入 token 数。")
    cache_read_tokens: int = Field(default=0, ge=0, description="缓存读取 token 数。")
    cache_write_tokens: int = Field(default=0, ge=0, description="缓存写入 token 数。")
    output_tokens: int = Field(..., ge=0, description="计费总输出 token 数（含 reasoning_tokens）。")
    reasoning_tokens: int = Field(default=0, ge=0, description="其中推理/思考 token 数。")
    total_tokens: int = Field(default=0, ge=0, description="四项正交 token 总和。")
    tool_calls: int = Field(default=0, ge=0, description="模型发起的工具调用次数。")
    steps: int = Field(default=0, ge=0, description="交互步骤数。")
    cost_usd: float | None = Field(default=None, ge=0.0, description="单任务美元成本；未命中单价表时为 None。")
    pricing_matched: str | None = Field(default=None, description="命中的 pricing.yaml 条目键名。")
    source: str = Field(..., min_length=1, description="底层采集数据源标识。")

    @model_validator(mode="after")
    def _ensure_conservation(self) -> TrialMetrics:
        """强制校验四项正交守恒；构造时未显式传 total_tokens 则自动补齐。

        total_tokens 为 0 而四项之和不为 0 时，把 total_tokens 补成四项之和；传入了与四项之和不同的值则抛 ValueError（"token 不守恒：…"）。
        所以每条写出的记录都满足 total_tokens 等于四项之和。
        """
        expected = self.uncached_input_tokens + self.cache_read_tokens + self.cache_write_tokens + self.output_tokens
        if self.total_tokens == 0 and expected > 0:
            object.__setattr__(self, "total_tokens", expected)
        elif self.total_tokens != expected:
            raise ValueError(f"token 不守恒：total_tokens={self.total_tokens} != 四项之和 {expected}")
        return self

    @classmethod
    def from_raw(
        cls,
        raw: RawUsage,
        *,
        harness: str,
        model: str | None,
        pricing: PricingTable,
    ) -> TrialMetrics:
        """由 RawUsage 按统一口径归一化并计算美元成本。

        两个口径开关在这里换成统一的记账方式。
        三个真实试次各对应一种情况：
        - DeepSeek（dsh_session_zstd）：输入本来就不含缓存，输出本来就含思考，两个数直接用；
        - Codex（codex_context_jsonl）：input_tokens=542840 里含缓存读 434884，所以 uncached_input 是 107956；
        - OpenCode 经 result.json：output_tokens=3128 不含思考 4969，所以计费输出是 8097。
        单价按 pricing.match(model) 找；找不到时 cost_usd 和 pricing_matched 都是 None。
        """
        uncached_in = (
            raw.input_tokens - raw.cache_read_tokens - raw.cache_write_tokens
            if raw.input_includes_cached
            else raw.input_tokens
        )
        billed_out = raw.output_tokens if raw.output_includes_reasoning else raw.output_tokens + raw.reasoning_tokens
        total = uncached_in + raw.cache_read_tokens + raw.cache_write_tokens + billed_out
        matched_key, rate = pricing.match(model)
        cost = rate.cost_usd(uncached_in, raw.cache_read_tokens, raw.cache_write_tokens, billed_out) if rate else None
        return cls(
            harness=harness,
            model=model,
            uncached_input_tokens=uncached_in,
            cache_read_tokens=raw.cache_read_tokens,
            cache_write_tokens=raw.cache_write_tokens,
            output_tokens=billed_out,
            reasoning_tokens=raw.reasoning_tokens,
            total_tokens=total,
            tool_calls=raw.tool_calls,
            steps=raw.steps,
            cost_usd=cost,
            pricing_matched=matched_key,
            source=raw.source,
        )

    def to_dict(self) -> dict[str, Any]:
        """导出为标准 metrics.json 字典，键用别名（协议版本写作 schema，而不是 schema_version）。"""
        return self.model_dump(by_alias=True)


class VerifyCheck(BaseModel):
    """单条 verify 门禁检查项。

    name 是检查项名，detail 是给人看的诊断（带各项数值）。
    例：
    VerifyCheck(name='conservation', passed=True, detail='total=59728, raw_total=59728, uncached=19121')。
    """
    model_config = ConfigDict(frozen=True)

    name: str = Field(..., min_length=1, description="检查项名称。")
    passed: bool = Field(..., description="是否通过。")
    detail: str = Field(..., description="诊断详情。")


class VerifyReport(BaseModel):
    """单题验收门禁报告。

    passed 只有在全部检查项都通过时才是 True。
    extract_trial() 自己抛错（模型校验失败、harness 没有采集器）时，checks 里只有一项 schema_validation，metrics 是 None。
    """
    model_config = ConfigDict(frozen=True)

    passed: bool = Field(..., description="全部检查项是否通过。")
    trial: str = Field(..., description="试次目录路径。")
    checks: list[VerifyCheck] = Field(default_factory=list, description="逐项检查结果。")
    metrics: TrialMetrics | None = Field(default=None, description="提取并归一化后的效率指标。")


class BatchEfficiency(BaseModel):
    """批次级效率指标汇总（剔除 0-token 基建失败试次）。

    "0-token 试次"指 total_tokens 为 0 的记录，多半是环境没起来、智能体一步都没跑，计入均值会把数字拉低。
    各平均值的分母是 counted_trials；成本的平均值和总和只对命中单价的试次计算（priced_trials 个），所以 avg_cost_usd_per_task 可能和 counted_trials 对不上。
    cache_hit_rate 是缓存读占"未缓存输入 + 缓存读"的比例。
    """
    model_config = ConfigDict(frozen=True)

    total_trials: int = Field(..., ge=0, description="批次总试次数。")
    counted_trials: int = Field(..., ge=0, description="计入效率均值的有效试次数（total_tokens > 0）。")
    priced_trials: int = Field(default=0, ge=0, description="命中单价表的试次数。")
    avg_tokens_per_task: float | None = Field(default=None, description="单任务平均总 token 数。")
    avg_uncached_input_tokens: float | None = Field(default=None, description="单任务平均未缓存输入 token 数。")
    avg_cache_read_tokens: float | None = Field(default=None, description="单任务平均缓存读取 token 数。")
    avg_output_tokens: float | None = Field(default=None, description="单任务平均计费输出 token 数。")
    avg_cost_usd_per_task: float | None = Field(default=None, description="单任务平均成本（USD）。")
    total_cost_usd: float | None = Field(default=None, description="批次总成本（USD）。")
    avg_tool_calls_per_task: float | None = Field(default=None, description="单任务平均工具调用次数。")
    cache_hit_rate: float | None = Field(default=None, description="总输入缓存命中率。")
    missing_pricing_models: list[str] = Field(default_factory=list, description="缺少单价配置的模型列表。")


# ---------------------------------------------------------------------------
# 公共辅助函数
# ---------------------------------------------------------------------------

def _read_json_safe(path: Path) -> dict[str, Any]:
    """读取试次里的小 JSON 文件并返回字典；文件不存在、解析失败或内容不是字典时返回 {}。

    Harbor 会把 result.json 里的部分数值写成不带引号的 [REDACTED]（例："output": [REDACTED]），标准 JSON 解析器会拒绝它，所以先把这种占位符换成 null。
    NaN 和 Infinity 也换成 None，避免非法数值进入计算。
    """
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r'([:\[,]\s*)\[REDACTED\](?=\s*[,}\]])', r"\1null", text)
    try:
        data = json.loads(text, parse_constant=lambda _: None)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _int(value: Any, default: int = 0) -> int:
    """把 JSON 里的整数或浮点数转成 int；bool、字符串、None 都当作 default（0）。"""
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _decompress_zstd(path: Path) -> str:
    """把 zstd 压缩的文本解成字符串：优先用 zstandard 库，没装或失败时退到命令行的 zstd。"""
    try:
        import zstandard  # type: ignore

        with path.open("rb") as fh:
            return zstandard.ZstdDecompressor().stream_reader(fh).read().decode("utf-8", errors="replace")
    except Exception:
        return subprocess.check_output(["zstd", "-dc", str(path)], text=True, errors="replace")


def _clean_model_name(model: str | None) -> str | None:
    """把记录里的模型名整理成可以查单价的名字；占位名或空值返回 None。

    去掉首尾空白；取最后一个 '/' 之后的部分（去掉 provider 前缀）和第一个 '#' 之前的部分。
    例：
    'openai/glm-5.3-flash-workbuddy' → 'glm-5.3-flash-workbuddy'，
    'deepseek-official/deepseek-v4.1-flash#free' → 'deepseek-v4.1-flash'。
    'solver' 和 'default' 不是模型名（WorkBuddy 用它们表示角色），返回 None。
    """
    if not model:
        return None
    name = str(model).strip()
    if not name or name in ("solver", "default"):
        return None
    if "/" in name:
        name = name.split("/")[-1]
    if "#" in name:
        name = name.split("#")[0]
    return name.strip() or None


def harness_key(name: str | None) -> str:
    """只凭名字把执行框架归一成 COLLECTORS 的键，即 detect_meta() 里按名字判断的那一部分，不看特征文件。

    手里只有框架的标识、没有试次目录的调用方用它（例：Studio 核对一个评测声明的框架有没有采集器）。
    名字里没有认识的词时原样返回小写的名字，空名字返回空串。
    例：'codex-acp' 是 'codex'，'rrsi-terminus2' 原样是 'rrsi-terminus2'，None 是 ''。
    """
    text = str(name or "").lower()
    for word, key in (("deepseek", "deepseek-harness"), ("dsh", "deepseek-harness"), ("codex", "codex"), ("opencode", "opencode"), ("tau2", "tau2")):
        if word in text:
            return key
    return text


def detect_meta(trial_dir: Path, harness: str | None = None, model: str | None = None) -> tuple[str, str | None]:
    """从标准产物推断 Harness 与真实模型名，返回 (归一化后的 harness, 模型名或 None)。

    harness 优先用调用方传入的值；否则依次看 trial.json 的 runner、agent/acp-summary.json、agent/trajectory.json、result.json 里的名字，
      再按关键字和特征文件归一：名字含 deepseek 或 dsh，或有 agent/dsh-home/…/session*.zstd，是 'deepseek-harness'；
    含 codex，或有 rollout-*.jsonl、agent/codex-context.jsonl，是 'codex'；含 opencode，或有 agent/oc-output.txt、opencode*.db，
      是 'opencode'；trial.json 的 runner 是 tau2（τ-bench 2 的原生运行器）是 'tau2'；
      都不满足时用小写的原始名字，为空则是 'unknown'。

    模型名取第一个能用的候选，
      顺序是：调用方传入的值、trial.json 的 model、trajectory.json 的 agent.model_name、result.json 里 config.agent.kwargs.connection.backend_model_name、acp-summary.json 的 requested_model 等；每个候选都先经 _clean_model_name()。

    例：试次 fix-code-vulnerability__jGid97s → ('deepseek-harness', 'glm-5.3-flash-workbuddy')。
    """
    result = _read_json_safe(trial_dir / "result.json")
    traj = _read_json_safe(trial_dir / "agent" / "trajectory.json")
    acp_sum = _read_json_safe(trial_dir / "agent" / "acp-summary.json")
    trial = _read_json_safe(trial_dir / "trial.json")

    raw_harness = harness or (
        trial.get("runner")
        or acp_sum.get("registry_entry_id")
        or (traj.get("agent") or {}).get("name")
        or (result.get("agent_info") or {}).get("name")
        or result.get("agent")
        or result.get("agent_name")
        or ""
    )
    h_lower = str(raw_harness).lower()
    key = harness_key(h_lower)
    if key == "deepseek-harness" or list((trial_dir / "agent" / "dsh-home").glob("sessions/*/*/session*.zstd")):
        norm_harness = "deepseek-harness"
    elif key == "codex" or list((trial_dir / "agent").rglob("rollout-*.jsonl")) or (trial_dir / "agent" / "codex-context.jsonl").is_file():
        norm_harness = "codex"
    elif key == "opencode" or (trial_dir / "agent" / "oc-output.txt").is_file() or list(trial_dir.rglob("opencode*.db")):
        norm_harness = "opencode"
    elif key == "tau2" or trial.get("runner") == "tau2":
        norm_harness = "tau2"
    else:
        norm_harness = h_lower or "unknown"

    cfg_agent = (result.get("config") or {}).get("agent") or {}
    cfg_conn = (cfg_agent.get("kwargs") or {}).get("connection") or {}
    candidates = (
        model,
        trial.get("model"),
        (traj.get("agent") or {}).get("model_name"),
        cfg_conn.get("backend_model_name"),
        acp_sum.get("requested_model"),
        result.get("model"),
        cfg_agent.get("model_name"),
    )
    resolved_model = next((_clean_model_name(c) for c in candidates if _clean_model_name(c)), None)
    return norm_harness, resolved_model


def _trajectory_tool_calls(trial_dir: Path) -> tuple[int | None, int | None]:
    """独立读取轨迹中的工具调用数与步骤数，供采集兜底及 verify 交叉核对。

    返回 (工具调用数或 None, 步骤数或 None)。
    三种来源按顺序尝试：
    1. agent/trajectory.json（Harbor 的格式）：steps 的个数是步骤数，每步 tool_calls 的个数相加是调用数；
    2. trajectory/acp_trajectory.jsonl 或 agent/acp_trajectory.jsonl（ACP 的事件流）：type 为 tool_call 的事件按 tool_call_id 去重计数，
         没有 id 的按条数计；agent_message 和 agent_thought 事件的个数是步骤数；
    3. result.json 的 n_tool_calls：只有调用数，没有步骤数。
    4. trial.json（评测的 worker 为没有逐试次目录的运行器建的试次目录，例：τ-bench 2）：它指回的原生对话里，
         role 为 assistant 的消息条数是步骤数，这些消息的 tool_calls 的个数相加是调用数。
    都没有时返回 (None, None)，verify_trial() 据此跳过交叉核对。
    """
    traj = _read_json_safe(trial_dir / "agent" / "trajectory.json")
    steps = traj.get("steps")
    if isinstance(steps, list) and steps:
        calls = sum(len(s.get("tool_calls") or []) for s in steps if isinstance(s, dict))
        return calls, len(steps)

    for rel in ("trajectory/acp_trajectory.jsonl", "agent/acp_trajectory.jsonl"):
        p = trial_dir / rel
        if p.is_file():
            ids: set[str] = set()
            fallback_n = msg_steps = 0
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = ev.get("type")
                if t == "tool_call":
                    cid = ev.get("tool_call_id") or ev.get("id")
                    if cid:
                        ids.add(str(cid))
                    else:
                        fallback_n += 1
                elif t in ("agent_message", "agent_thought"):
                    msg_steps += 1
            return (len(ids) or fallback_n), msg_steps

    if (trial_dir / "trial.json").is_file():
        simulation, _ = _tau2_simulation(trial_dir)
        if simulation is not None:
            replies = [m for m in simulation.get("messages") or [] if isinstance(m, dict) and m.get("role") == "assistant"]
            return sum(len(m.get("tool_calls") or []) for m in replies), len(replies)

    res = _read_json_safe(trial_dir / "result.json")
    if isinstance(res.get("n_tool_calls"), int):
        return res["n_tool_calls"], None
    return None, None


# ---------------------------------------------------------------------------
# Harness 采集器（只搬运原始数值 + 声明口径开关）
# ---------------------------------------------------------------------------

def _collect_deepseek(trial_dir: Path) -> RawUsage:
    """DeepSeek Harness 的采集器。
    两种来源，优先第一种：

    1. agent/dsh-home/sessions/*/*/session.v4.jsonl.zstd：每条 assistant/message 事件带这一轮的用量，
         逐轮相加（inputTokens、cacheReadTokens、cacheWriteTokens、outputTokens、totalTokens）；tool/call 事件按 id 计数。
    2. result.json 的 agent_result（n_input_tokens、n_cache_tokens、n_output_tokens …），没有会话日志时使用。

    两种来源都是输入不含缓存、输出含思考。
    例：试次 fix-code-vulnerability__jGid97s 得到 RawUsage(source='dsh_session_zstd', input_tokens=19121, cache_read_tokens=39296, output_tokens=1311, tool_calls=10, steps=16, input_includes_cached=False, output_includes_reasoning=True, raw_total_tokens=59728)。
    """
    traj_calls, traj_steps = _trajectory_tool_calls(trial_dir)
    zstds = sorted((trial_dir / "agent" / "dsh-home").rglob("session*.jsonl.zstd"))
    if zstds:
        in_tok = cr_tok = cw_tok = out_tok = tot_tok = msg_steps = 0
        call_ids: set[str] = set()
        for zp in zstds:
            for line in _decompress_zstd(zp).splitlines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                etype, data = ev.get("type"), ev.get("data") or {}
                if etype == "assistant/message":
                    msg_steps += 1
                    u = data.get("usage") or {}
                    in_tok += _int(u.get("inputTokens"))
                    cr_tok += _int(u.get("cacheReadTokens"))
                    cw_tok += _int(u.get("cacheWriteTokens"))
                    out_tok += _int(u.get("outputTokens"))
                    tot_tok += _int(u.get("totalTokens"))
                elif etype == "tool/call":
                    # 按唯一标识计数：调用有 id 用 id，没有就用事件序号 seq。
                    cid = data.get("id") or ev.get("seq")
                    if cid is not None:
                        call_ids.add(str(cid))
        return RawUsage(
            source="dsh_session_zstd",
            input_tokens=in_tok,
            cache_read_tokens=cr_tok,
            cache_write_tokens=cw_tok,
            output_tokens=out_tok,
            tool_calls=len(call_ids),
            steps=traj_steps or msg_steps,
            input_includes_cached=False,
            output_includes_reasoning=True,
            raw_total_tokens=tot_tok or None,
        )

    ar = _read_json_safe(trial_dir / "result.json").get("agent_result") or {}
    return RawUsage(
        source="result_json",
        input_tokens=_int(ar.get("n_input_tokens")),
        cache_read_tokens=_int(ar.get("n_cache_tokens") or ar.get("n_cache_read_tokens")),
        cache_write_tokens=_int(ar.get("n_cache_creation_tokens")),
        output_tokens=_int(ar.get("n_output_tokens")),
        tool_calls=traj_calls or _int(ar.get("n_tool_calls")),
        steps=traj_steps or 0,
        input_includes_cached=False,
        output_includes_reasoning=True,
    )


def _collect_codex(trial_dir: Path) -> RawUsage:
    """Codex 的采集器。
    三种来源，按顺序尝试：

    1. agent/**/rollout-*.jsonl：取最后一条 token_count 事件里的 total_token_usage（累计值，不逐行相加）；
       function_call、custom_tool_call、local_shell_call 事件按 call_id 计数。
    2. agent/codex-context.jsonl：每个 response_end 事件带这次请求的用量，逐个相加。
    3. result.json 的 agent_result：输入是否已含缓存没有写明，由总数推断（见下面的 inclusive）。

    前两种来源里 Codex 报的 input_tokens 包含缓存命中（cached_input_tokens），输出包含思考，所以两个开关都是 True。
    例：试次 sam-cell-seg__NHkus5h（第二种来源）得到 input_tokens=542840、cache_read_tokens=434884、output_tokens=5287、reasoning_tokens=1008、raw_total_tokens=548127。
    """
    traj_calls, traj_steps = _trajectory_tool_calls(trial_dir)
    rollouts = sorted((trial_dir / "agent").rglob("rollout-*.jsonl"))
    if rollouts:
        last_usage: dict[str, Any] = {}
        call_ids: set[str] = set()
        for rp in rollouts:
            for line in rp.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                pl = ev.get("payload") or {}
                ptype = pl.get("type")
                if ptype == "token_count" and isinstance(pl.get("info"), dict):
                    u = pl["info"].get("total_token_usage")
                    if isinstance(u, dict):
                        # total_token_usage 是到这一刻的累计用量，后一条覆盖前一条，只留最后一条。
                        last_usage = u
                elif ptype in ("function_call", "custom_tool_call", "local_shell_call") and pl.get("call_id"):
                    call_ids.add(str(pl["call_id"]))
        if last_usage:
            return RawUsage(
                source="codex_rollout",
                input_tokens=_int(last_usage.get("input_tokens")),
                cache_read_tokens=_int(last_usage.get("cached_input_tokens")),
                cache_write_tokens=_int(last_usage.get("cache_write_input_tokens")),
                output_tokens=_int(last_usage.get("output_tokens")),
                reasoning_tokens=_int(last_usage.get("reasoning_output_tokens")),
                tool_calls=len(call_ids) if call_ids else (traj_calls or 0),
                steps=traj_steps or 0,
                input_includes_cached=True,
                output_includes_reasoning=True,
                raw_total_tokens=_int(last_usage.get("total_tokens")) or None,
            )

    ctx = trial_dir / "agent" / "codex-context.jsonl"
    if ctx.is_file():
        in_tok = cr_tok = cw_tok = out_tok = rea_tok = tot_tok = 0
        for line in ctx.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("event") == "response_end" and isinstance(ev.get("usage"), dict):
                u = ev["usage"]
                in_det = u.get("input_tokens_details") or {}
                out_det = u.get("output_tokens_details") or {}
                in_tok += _int(u.get("input_tokens"))
                cr_tok += _int(in_det.get("cached_tokens"))
                cw_tok += _int(in_det.get("cache_write_tokens") or in_det.get("cache_creation_tokens"))
                out_tok += _int(u.get("output_tokens"))
                rea_tok += _int(out_det.get("reasoning_tokens"))
                tot_tok += _int(u.get("total_tokens"))
        if in_tok or out_tok:
            return RawUsage(
                source="codex_context_jsonl",
                input_tokens=in_tok,
                cache_read_tokens=cr_tok,
                cache_write_tokens=cw_tok,
                output_tokens=out_tok,
                reasoning_tokens=rea_tok,
                tool_calls=traj_calls or 0,
                steps=traj_steps or 0,
                input_includes_cached=True,
                output_includes_reasoning=True,
                raw_total_tokens=tot_tok or None,
            )

    ar = _read_json_safe(trial_dir / "result.json").get("agent_result") or {}
    in_tok = _int(ar.get("n_input_tokens"))
    cr_tok = _int(ar.get("n_cache_tokens") or ar.get("n_cache_read_tokens"))
    cw_tok = _int(ar.get("n_cache_creation_tokens"))
    out_tok = _int(ar.get("n_output_tokens"))
    tot_tok = _int(ar.get("total_tokens")) or None
    # result.json 没写明 input_tokens 是否已含缓存，用总数推断：总数等于 input + output，说明 input 已含缓存；
    # 没有总数时，只有 input 不小于缓存读、缓存读大于 0、且用量不是来自 ACP 原生记录时才当作已含。
    inclusive = (tot_tok == in_tok + out_tok) if tot_tok else (in_tok >= cr_tok > 0 and ar.get("usage_source") != "agent_native_acp")
    return RawUsage(
        source="result_json",
        input_tokens=in_tok,
        cache_read_tokens=cr_tok,
        cache_write_tokens=cw_tok,
        output_tokens=out_tok,
        reasoning_tokens=_int((ar.get("usage_details") or {}).get("thought_tokens")),
        tool_calls=traj_calls if traj_calls is not None else _int(ar.get("n_tool_calls")),
        steps=traj_steps or 0,
        input_includes_cached=inclusive,
        output_includes_reasoning=True,
        raw_total_tokens=tot_tok,
    )


def _collect_terminus2(trial_dir: Path) -> RawUsage:
    """Terminus-2 的采集器（Harbor 自带的终端智能体，按原生方式在容器里跑）。

    Harbor 把这个智能体每次模型调用的用量累加后写在 result.json 的 agent_result 里：
    n_input_tokens 含缓存命中（例：一次试次是 601763，其中命中 544832），n_cache_tokens 是其中命中的部分，n_output_tokens 是计费的输出（含思考）。
    这三项多数试次正好等于 agent/trajectory.json 各步 metrics 里 prompt_tokens、cached_tokens、completion_tokens 的和，个别试次对不上，所以不拿轨迹当总数核对。
    工具调用数和步数取轨迹（_trajectory_tool_calls）。原始记录里没有总数，conservation 这一项验收时跳过。
    例：试次 cancel-async-tasks__wNabqgk 得到 RawUsage(source='harbor_agent_result', input_tokens=268584, cache_read_tokens=241984, output_tokens=31209, tool_calls=30, steps=23,
                    input_includes_cached=True, output_includes_reasoning=True)。
    """
    agent = _read_json_safe(trial_dir / "result.json").get("agent_result") or {}
    traj_calls, traj_steps = _trajectory_tool_calls(trial_dir)
    return RawUsage(
        source="harbor_agent_result",
        input_tokens=_int(agent.get("n_input_tokens")),
        cache_read_tokens=_int(agent.get("n_cache_tokens") or agent.get("n_cache_read_tokens")),
        cache_write_tokens=_int(agent.get("n_cache_creation_tokens")),
        output_tokens=_int(agent.get("n_output_tokens")),
        tool_calls=traj_calls or 0,
        steps=traj_steps or 0,
        input_includes_cached=True,
        output_includes_reasoning=True,
    )


def _collect_opencode(trial_dir: Path) -> RawUsage:
    """OpenCode 的采集器。
    两种来源：

    1. agent/oc-output.txt（WorkBuddy 的逐行事件流，
         每行一个 JSON）：tool_use 事件计一次调用；step_finish 事件的 part.tokens 里 input、cache.read、cache.write、output、reasoning 逐轮相加。
       这里输入不含缓存，输出不含思考。
    2. result.json 的 agent_result（SkillsBench 等）：输出是否含思考由总数判断，total_tokens 等于 input + cache + output 时含思考，
         否则看 reasoning 是否为 0。

    例：skillsbench-v1.1 的试次 lake-warming-attribution-no-method-skills-observe__9d478d45（第二种来源）得到 input_tokens=48751、cache_read_tokens=80960、output_tokens=3128、reasoning_tokens=4969、output_includes_reasoning=False、raw_total_tokens=137808。
    """
    traj_calls, traj_steps = _trajectory_tool_calls(trial_dir)
    oc_log = trial_dir / "agent" / "oc-output.txt"
    if oc_log.is_file():
        in_tok = cr_tok = cw_tok = out_tok = rea_tok = calls = steps = 0
        for line in oc_log.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = ev.get("type")
            if etype == "tool_use":
                calls += 1
            elif etype == "step_finish":
                steps += 1
                t = (ev.get("part") or {}).get("tokens") or {}
                c = t.get("cache") or {}
                in_tok += _int(t.get("input"))
                cr_tok += _int(c.get("read"))
                cw_tok += _int(c.get("write"))
                out_tok += _int(t.get("output"))
                rea_tok += _int(t.get("reasoning"))
        if in_tok or out_tok or cr_tok:
            return RawUsage(
                source="opencode_jsonl",
                input_tokens=in_tok,
                cache_read_tokens=cr_tok,
                cache_write_tokens=cw_tok,
                output_tokens=out_tok,
                reasoning_tokens=rea_tok,
                tool_calls=calls if calls else (traj_calls or 0),
                steps=traj_steps or steps,
                input_includes_cached=False,
                output_includes_reasoning=False,
            )

    res = _read_json_safe(trial_dir / "result.json")
    ar = res.get("agent_result") or {}
    in_tok = _int(ar.get("n_input_tokens"))
    cr_tok = _int(ar.get("n_cache_read_tokens") or ar.get("n_cache_tokens"))
    cw_tok = _int(ar.get("n_cache_creation_tokens"))
    out_tok = _int(ar.get("n_output_tokens"))
    rea_tok = _int((ar.get("usage_details") or {}).get("thought_tokens"))
    tot_tok = _int(ar.get("total_tokens")) or None
    # 输出是否已含思考没有写明：总数恰好等于四项相加，说明 output 已经含思考；否则（总数多出了思考的部分）只有 reasoning 为 0 时记作已含，这时两种口径没有差别。
    out_includes_rea = True if (tot_tok and tot_tok == in_tok + cr_tok + cw_tok + out_tok) else (rea_tok == 0)
    return RawUsage(
        source="result_json",
        input_tokens=in_tok,
        cache_read_tokens=cr_tok,
        cache_write_tokens=cw_tok,
        output_tokens=out_tok,
        reasoning_tokens=rea_tok,
        tool_calls=traj_calls if traj_calls is not None else _int(ar.get("n_tool_calls") or res.get("n_tool_calls")),
        steps=traj_steps or 0,
        input_includes_cached=False,
        output_includes_reasoning=out_includes_rea,
        raw_total_tokens=tot_tok,
    )


def _tau2_simulation(trial_dir: Path) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """按试次目录里的 trial.json 找回 τ-bench 2 这一时试次的 simulation，返回 (simulation 或 None, trial.json 的内容)。

    trial.json 的 results 是原生文件相对试次目录的路径；文件里 simulations 列表的一项是一个试次，按 trial.json 的 simulation（id）找，找不到再按 index。
    原生文件自己就是一条 simulation（目录格式，一个文件一个试次）时直接用它。
    例：trial.json 是 {"results": "../../results.json", "simulation": "c54d40ae-…", "index": 0} 时，读 ../../results.json，取 id 是 c54d40ae-… 的那一项。
    """
    pointer = _read_json_safe(trial_dir / "trial.json")
    source = trial_dir / str(pointer.get("results") or "")
    data = _read_json_safe(source) if pointer.get("results") else {}
    simulations = data.get("simulations") if isinstance(data, dict) else None
    if not isinstance(simulations, list):
        simulations = [data] if isinstance(data, dict) and data.get("messages") is not None else []
    for simulation in simulations:
        if isinstance(simulation, dict) and pointer.get("simulation") and simulation.get("id") == pointer["simulation"]:
            return simulation, pointer
    index = pointer.get("index")
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(simulations) and isinstance(simulations[index], dict):
        return simulations[index], pointer
    return None, pointer


def _collect_tau2(trial_dir: Path) -> RawUsage:
    """τ-bench 2 原生运行器（tau2 CLI）的采集器。

    tau2 把一次运行的全部试次写进同一个 results.json，没有逐试次的目录；评测的 worker 为每个试次建一个目录，里面的 trial.json 指回那个文件（见 _tau2_simulation）。
    用量取被测 Agent 的每条回复（role 为 assistant 的消息）：
    - raw_data.usage 是服务商的原样回复，字段最全：prompt_tokens 含缓存命中（未命中的另记在 prompt_cache_miss_tokens，命中的记在 prompt_cache_hit_tokens），
      completion_tokens 含思考（其中思考的部分记在 completion_tokens_details.reasoning_tokens），total_tokens 是两者之和；
    - 没带 raw_data 的回复用消息自己的 usage，只有 prompt_tokens 和 completion_tokens，缓存和思考都记 0。
    两种来源都是输入已含缓存、输出已含思考；逐条相加，tool_calls 按 id 去重，steps 是回复的条数。
    raw_total_tokens 是各条 total_tokens 的和，只带 raw_data 的回复才有这个数；有回复不带时它是 None，验收时跳过守恒核对。
    用户模拟器的消息（role 为 user）不是被测 Agent 的消耗，不计。
    例：试次 TAU-C05-trial-0 的 7 条回复合计 prompt_tokens=38288、completion_tokens=1923，5 次工具调用，
      得到 RawUsage(source='tau2_results', input_tokens=38288, cache_read_tokens=<缓存命中>, output_tokens=1923, tool_calls=5, steps=7,
                    input_includes_cached=True, output_includes_reasoning=True, raw_total_tokens=40211)。
    trial.json 指回的 simulation 找不到时抛 ValueError。
    """
    simulation, _ = _tau2_simulation(trial_dir)
    if simulation is None:
        raise ValueError("trial.json 指回的 simulation 不存在，无法采集效率指标")
    in_tok = cr_tok = cw_tok = out_tok = rea_tok = tot_tok = 0
    steps = calls = 0
    # 带用量的回复数，以及其中带 total_tokens 的条数：只有每条都带总数时，总数才能用来做守恒核对。
    usage_count = total_count = 0
    call_ids: set[str] = set()
    for message in simulation.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        steps += 1
        raw = message.get("raw_data") if isinstance(message.get("raw_data"), dict) else {}
        usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else (message.get("usage") if isinstance(message.get("usage"), dict) else {})
        prompt_details = usage.get("prompt_tokens_details") or {}
        usage_count += 1
        total_count += isinstance(usage.get("total_tokens"), int)
        in_tok += _int(usage.get("prompt_tokens") or usage.get("input_tokens"))
        out_tok += _int(usage.get("completion_tokens") or usage.get("output_tokens"))
        tot_tok += _int(usage.get("total_tokens"))
        cr_tok += _int(usage.get("prompt_cache_hit_tokens") if usage.get("prompt_cache_hit_tokens") is not None else prompt_details.get("cached_tokens"))
        cw_tok += _int(prompt_details.get("cache_write_tokens"))
        rea_tok += _int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens"))
        for call in message.get("tool_calls") or []:
            calls += 1
            if isinstance(call, dict) and call.get("id"):
                call_ids.add(str(call["id"]))
    return RawUsage(
        source="tau2_results",
        input_tokens=in_tok,
        cache_read_tokens=cr_tok,
        cache_write_tokens=cw_tok,
        output_tokens=out_tok,
        reasoning_tokens=rea_tok,
        tool_calls=len(call_ids) or calls,
        steps=steps,
        input_includes_cached=True,
        output_includes_reasoning=True,
        raw_total_tokens=tot_tok if usage_count and usage_count == total_count else None,
    )


CollectorFn = Callable[[Path], RawUsage]
# 归一化后的 harness 名 → 采集器。
# detect_meta() 归一出的名字必须在这里有一项，否则 extract_trial() 报"未注册的 harness 采集器"。
# 这里写的是内置框架的；其余的来自 tools/collectors/ 下的文件（见 sync_collectors），接入新的框架不改这个字典。
COLLECTORS: dict[str, CollectorFn] = {
    "deepseek-harness": _collect_deepseek,
    "codex": _collect_codex,
    "opencode": _collect_opencode,
    "tau2": _collect_tau2,
    "rrsi-terminus2": _collect_terminus2,
}

#: tools/collectors/ 里加载不了的采集器文件，{文件名: 原因}；给"接入评测"的进度清单用（见 collector_problems）。
COLLECTOR_FAILURES: dict[str, str] = {}
#: 每个采集器文件登记到哪个键，{文件名: (读它时文件的状态, 归一后的框架名)}。
_collector_files: dict[str, tuple[tuple[int, int], str]] = {}
#: 上一次扫 tools/collectors/ 时的文件状态；文件没增删改就不再扫。
_collector_scan: dict[str, Any] = {"stamp": None}
_collector_lock = threading.Lock()


def _collector_stamp():
    """tools/collectors/ 的文件状态：每个采集器文件（下划线开头的除外）的（文件名, 修改时间, 大小），按文件名排起来的元组。"""
    folder = COLLECTOR_FOLDER
    return tuple((file.name, file.stat().st_mtime_ns, file.stat().st_size)
                 for file in sorted(folder.glob("*.py")) if not file.name.startswith("_")) if folder.is_dir() else ()


def sync_collectors():
    """让 COLLECTORS 跟上 tools/collectors/ 里的文件：新加的现在就加载，改过的重新加载，删掉的撤掉。

    一个采集器文件写两样：HARNESS（这个采集器对应的执行框架，经 harness_key() 归一后作为 COLLECTORS 的键）和 collect(trial_dir) -> RawUsage，
    写法见 tools/collectors/__init__.py。文件名随意。
    导入本模块时同步一次；之后 extract_trial() 和 has_collector() 每次调用前再看一眼文件状态，没变就什么都不做，
    所以服务运行中加一个采集器文件不用重启进程。
    一个文件加载不了（有语法错误、缺依赖、HARNESS 和别的采集器重复）不拖累其它的：原因记在 COLLECTOR_FAILURES，改好后下一次调用自动重新加载；
    改坏了之前加载成功的文件时，上一次的采集器接着用，和适配器的做法一致。
    """
    stamp = _collector_stamp()
    if stamp == _collector_scan["stamp"]:
        return
    with _collector_lock:
        if stamp == _collector_scan["stamp"]:
            return
        files = dict(_collector_files)
        for name in [name for name in files if name not in {row[0] for row in stamp}]:
            # 文件删掉了：它登记的那一项一起撤掉。
            COLLECTORS.pop(files.pop(name)[1], None)
        failures = {}
        for name, mtime, size in stamp:
            known = files.get(name)
            if known is not None and known[0] == (mtime, size):
                continue
            module_name = f"{__package__}.collectors.{name[:-3]}"
            try:
                # 改过的文件先从 sys.modules 里拿掉，这次从磁盘重新读；第一次加载不拿，理由同 env_interface.registry 的 _load。
                if known is not None:
                    sys.modules.pop(module_name, None)
                module = importlib.import_module(module_name)
                key, collect = harness_key(module.HARNESS), module.collect
                if not callable(collect):
                    raise TypeError("collect 不是函数")
                # 内置的、别的文件登记的键不能覆盖；同一个文件改过之后还登记到原来的键上是重新加载。
                if key in COLLECTORS and not (known is not None and known[1] == key):
                    raise ValueError(f"执行框架 {key!r} 已经有采集器，这一个没有登记")
                if known is not None and known[1] != key:
                    COLLECTORS.pop(known[1], None)
                COLLECTORS[key] = collect
                files[name] = ((mtime, size), key)
            except Exception as exc:  # 采集器的代码什么错都可能抛，这里只负责不让它打断别的采集器
                failures[name] = f"{type(exc).__name__}: {exc}"
                # 服务日志里留一行，启动时就加载不了的采集器从这里能看出来。
                print(f"采集器 tools/collectors/{name} 加载失败：{failures[name]}", file=sys.stderr, flush=True)
        _collector_files.clear()
        _collector_files.update(files)
        COLLECTOR_FAILURES.clear()
        COLLECTOR_FAILURES.update(failures)
        _collector_scan["stamp"] = stamp


def has_collector(harness: str | None) -> bool:
    """这个执行框架有没有采集器（内置的，或 tools/collectors/ 里的）；名字先经 harness_key() 归一。

    手里只有框架的标识、没有试次目录的调用方用它（例：Studio 核对一个评测声明的框架有没有采集器）。
    例：has_collector('codex-acp') 是 True，has_collector('nope') 是 False。
    """
    sync_collectors()
    return harness_key(harness) in COLLECTORS


def collector_problems() -> list[dict[str, str]]:
    """tools/collectors/ 里加载不了的采集器文件，每项 {"file", "harness", "error"}；给"接入评测"的进度清单用。

    harness 是文件里写的 HARNESS 归一后的名字，只读源码、不执行它；文件里读不出来时是 None。
    例：刚写的 clbench.py 少了一个右括号时是 [{"file": "clbench.py", "harness": "clbench", "error": "SyntaxError: invalid syntax (clbench.py, line 12)"}]。
    """
    sync_collectors()
    rows = []
    for name, error in sorted(COLLECTOR_FAILURES.items()):
        declared = None
        try:
            tree = ast.parse((COLLECTOR_FOLDER / name).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            tree = None
        for node in tree.body if tree else []:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "HARNESS" for t in node.targets) \
                    and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                declared = harness_key(node.value.value)
        rows.append(dict(file=name, harness=declared, error=error[:300]))
    return rows


sync_collectors()


# ---------------------------------------------------------------------------
# 对外接口（extract / record / read / verify / summarize）
# ---------------------------------------------------------------------------

def extract_trial(
    trial_dir: str | Path,
    *,
    harness: str | None = None,
    model: str | None = None,
    pricing_path: Path = PRICING_PATH,
) -> tuple[TrialMetrics, RawUsage]:
    """采集并归一化单题效率指标，返回 (TrialMetrics, RawUsage)。
    只读，不写文件。

    harness 和 model 不传时由 detect_meta() 推断，传入时优先采用。
    归一后的 harness 在 COLLECTORS 里没有采集器时抛 ValueError，消息列出已注册的名字。
    pricing_path 默认是 configs/pricing.yaml，验收时可以换一份单价表。
    """
    root = Path(trial_dir)
    sync_collectors()
    norm_harness, resolved_model = detect_meta(root, harness=harness, model=model)
    collector = COLLECTORS.get(norm_harness)
    if collector is None:
        raise ValueError(f"未注册的 harness 采集器: {norm_harness!r}（已注册: {', '.join(sorted(COLLECTORS))}）")
    raw = collector(root)
    metrics = TrialMetrics.from_raw(raw, harness=norm_harness, model=resolved_model, pricing=PricingTable.load(pricing_path))
    return metrics, raw


def record_trial(
    trial_dir: str | Path,
    *,
    harness: str | None = None,
    model: str | None = None,
    pricing_path: Path = PRICING_PATH,
) -> TrialMetrics:
    """采集单题效率指标并原子写入 <trial_dir>/metrics.json，返回写出的指标。

    按 .agents/skills/metrics-onboarding 的接入约定，评测的 runner 在一道题结束时调用它。
    写入走 tools.records.write_json（先写临时文件再 rename），所以同时读它的上层不会读到半份文件。
    """
    root = Path(trial_dir)
    metrics, _ = extract_trial(root, harness=harness, model=model, pricing_path=pricing_path)
    write_json(root / "metrics.json", metrics.to_dict())
    return metrics


def read_trial(trial_dir: str | Path, *, compute_missing: bool = False) -> TrialMetrics | None:
    """读取 <trial_dir>/metrics.json 并返回 TrialMetrics；文件不存在时返回 None，或按 compute_missing 即时计算。

    compute_missing=True 只计算不写盘，供 summarize_batch() 汇总那些还没有落盘 metrics.json 的试次。
    """
    root = Path(trial_dir)
    path = root / "metrics.json"
    if path.is_file():
        return TrialMetrics.model_validate(_read_json_safe(path))
    if compute_missing:
        metrics, _ = extract_trial(root)
        return metrics
    return None


def verify_trial(
    trial_dir: str | Path,
    *,
    harness: str | None = None,
    model: str | None = None,
    pricing_path: Path = PRICING_PATH,
) -> VerifyReport:
    """4 道验收门禁：非空 / 正交守恒 / 工具调用交叉核对 / 单价命中。
    返回 VerifyReport。

    - non_empty：试次有活动（有步骤、有调用或有 token）时，输出 token 和输入 token 必须都大于 0；
    - conservation：原始日志记了总数时（raw_total_tokens 不为 None），归一化后的 total_tokens 必须与它相等。
      这一条能发现口径开关填错：例如把"输入已含缓存"的来源错填成不含，总数就会多出一份缓存；
    - tool_calls_cross_check：_trajectory_tool_calls() 能从轨迹数出调用数时，必须与采集到的 tool_calls 相等；
    - pricing_hit：模型命中了单价表；试次有活动时成本还必须大于 0。

    extract_trial() 抛 ValidationError 或 ValueError 时，返回一份只有 schema_validation 一项、passed=False 的报告。
    例：对模块说明里的 DeepSeek 试次，四项全部通过，其中 conservation 的 detail 是 'total=59728, raw_total=59728, uncached=19121'。
    命令行 verify 按报告的 passed 给出退出码。
    """
    root = Path(trial_dir)
    try:
        metrics, raw = extract_trial(root, harness=harness, model=model, pricing_path=pricing_path)
    except (ValidationError, ValueError) as exc:
        return VerifyReport(
            passed=False,
            trial=str(root),
            checks=[VerifyCheck(name="schema_validation", passed=False, detail=str(exc))],
            metrics=None,
        )
    # active 表示试次真的跑过。
    # 一步没跑的试次（环境没起来）不要求有输出 token，也不要求算出正成本。
    active = metrics.steps > 0 or metrics.tool_calls > 0 or metrics.total_tokens > 0
    traj_calls, _ = _trajectory_tool_calls(root)

    checks = [
        VerifyCheck(
            name="non_empty",
            passed=(not active) or (metrics.output_tokens > 0 and (metrics.uncached_input_tokens + metrics.cache_read_tokens) > 0),
            detail=f"total={metrics.total_tokens}, out={metrics.output_tokens}, tool_calls={metrics.tool_calls}",
        ),
        VerifyCheck(
            name="conservation",
            passed=(raw.raw_total_tokens is None) or (raw.raw_total_tokens == metrics.total_tokens),
            detail=f"total={metrics.total_tokens}, raw_total={raw.raw_total_tokens}, uncached={metrics.uncached_input_tokens}",
        ),
        VerifyCheck(
            name="tool_calls_cross_check",
            passed=(traj_calls is None) or (metrics.tool_calls == traj_calls),
            detail=f"collected={metrics.tool_calls}, trajectory={traj_calls}",
        ),
        VerifyCheck(
            name="pricing_hit",
            passed=(metrics.pricing_matched is not None) and (not active or (metrics.cost_usd or 0.0) > 0.0),
            detail=f"model={metrics.model}, matched={metrics.pricing_matched}, cost_usd={metrics.cost_usd}",
        ),
    ]
    return VerifyReport(passed=all(c.passed for c in checks), trial=str(root), checks=checks, metrics=metrics)


def summarize_batch(trial_dirs: list[str | Path], *, compute_missing: bool = False) -> BatchEfficiency:
    """按有效试次（total_tokens > 0）聚合单任务平均 Token、成本（USD）与工具调用次数。

    没有 metrics.json 的试次默认跳过；compute_missing=True 时即时计算（不写盘）。

    例：对 benchmarks/skillsbench-v1.1/output/codex-smoke/2026-12-03/codex-smoke 运行 summarize --compute-missing，
      得到 total_trials=2、counted_trials=2、priced_trials=2、avg_tokens_per_task=335616.0、avg_cost_usd_per_task=0.018077、cache_hit_rate=0.8906。
    """
    rows: list[TrialMetrics] = []
    missing_pricing: set[str] = set()
    for d in trial_dirs:
        m = read_trial(d, compute_missing=compute_missing)
        # 没有 metrics.json 的试次，以及 0-token 的试次，都不计入。
        if not m or m.total_tokens <= 0:
            continue
        rows.append(m)
        if m.cost_usd is None and m.model:
            missing_pricing.add(m.model)

    n = len(rows)
    if n == 0:
        return BatchEfficiency(total_trials=len(trial_dirs), counted_trials=0, missing_pricing_models=sorted(missing_pricing))

    tot_in_all = sum(r.uncached_input_tokens + r.cache_read_tokens for r in rows)
    tot_cr = sum(r.cache_read_tokens for r in rows)
    priced = [r.cost_usd for r in rows if r.cost_usd is not None]
    return BatchEfficiency(
        total_trials=len(trial_dirs),
        counted_trials=n,
        priced_trials=len(priced),
        avg_tokens_per_task=round(sum(r.total_tokens for r in rows) / n, 1),
        avg_uncached_input_tokens=round(sum(r.uncached_input_tokens for r in rows) / n, 1),
        avg_cache_read_tokens=round(tot_cr / n, 1),
        avg_output_tokens=round(sum(r.output_tokens for r in rows) / n, 1),
        avg_cost_usd_per_task=round(sum(priced) / len(priced), 6) if priced else None,
        total_cost_usd=round(sum(priced), 6) if priced else None,
        avg_tool_calls_per_task=round(sum(r.tool_calls for r in rows) / n, 2),
        cache_hit_rate=round(tot_cr / tot_in_all, 4) if tot_in_all > 0 else 0.0,
        missing_pricing_models=sorted(missing_pricing),
    )


def _find_trial_dirs(root: Path) -> list[Path]:
    """把 summarize 的目标解析成试次目录列表。

    目标自己带 result.json、metrics.json 或 trial.json 时，它就是一个试次，
      返回 [root]；否则在它下面递归找两类目录（去重后排序）：带 result.json、且旁边有 agent/ 或 trajectory/ 的，
      以及带 trial.json 的（评测的 worker 为没有逐试次目录的运行器建的试次目录）。
    例：对上面 codex-smoke 那个批次目录，返回它的两个试次目录 dialogue-parser__416a91a3 和 edit-pdf__44a8747e；对其中的一个试次目录，返回 [它自己]。
    例：对 τ-bench 2 的一次运行 output/runs/<run_id>/，返回 native/trials/ 下的每个试次目录。
    """
    if any((root / name).is_file() for name in ("result.json", "metrics.json", "trial.json")):
        return [root]
    found = {p.parent for p in root.rglob("result.json") if (p.parent / "agent").is_dir() or (p.parent / "trajectory").is_dir()}
    found |= {p.parent for p in root.rglob("trial.json")}
    return sorted(found)


def main(argv: list[str] | None = None) -> int:
    """命令行入口：record 打印写出的指标；verify 打印报告，退出码 0 表示通过、1 表示不通过；summarize 打印批次汇总。"""
    parser = argparse.ArgumentParser(prog="python3 -B -m tools.metrics", description="统一效率指标采集、验收与聚合")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name in ("record", "verify"):
        p = sub.add_parser(name)
        p.add_argument("trial_dir", type=Path)
        p.add_argument("--harness")
        p.add_argument("--model")
        p.add_argument("--pricing", type=Path, default=PRICING_PATH)

    p_sum = sub.add_parser("summarize")
    p_sum.add_argument("target", type=Path)
    p_sum.add_argument("--compute-missing", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "record":
        out = record_trial(args.trial_dir, harness=args.harness, model=args.model, pricing_path=args.pricing)
        print(out.model_dump_json(by_alias=True, indent=2))
        return 0
    if args.cmd == "verify":
        report = verify_trial(args.trial_dir, harness=args.harness, model=args.model, pricing_path=args.pricing)
        print(report.model_dump_json(by_alias=True, indent=2))
        return 0 if report.passed else 1
    if args.cmd == "summarize":
        out = summarize_batch(_find_trial_dirs(args.target), compute_missing=args.compute_missing)
        print(out.model_dump_json(indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
