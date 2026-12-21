---
name: metrics-onboarding
description: 将新 Benchmark 或新 Harness 接入统一效率指标（Token、Avg.Cost/Task 美元、工具调用次数），产出 metrics.json 并通过 verify 验收。
---

# 效率指标接入指南

核心模式：单题结束时调用 `tools/metrics.py` 写出 `metrics.json`，所有上层（`env_interface`、`env_studio`、`./bench.sh summary`）统一读取 `metrics.json`。

## 1. 接入新 Benchmark

所用执行框架已有采集器时（`tools/metrics.py` 里内置的，或 `tools/collectors/` 下的文件），只需接入两处调用：

1. 单题结束处落盘：
   ```python
   from tools.metrics import record_trial
   record_trial(trial_dir, harness=harness, model=model)
   ```
2. 结果展示与批次汇总处读取：
   ```python
   from tools.metrics import read_trial, summarize_batch
   ```

写不出来（例：这种执行框架还没有采集器）只记一行日志，不影响评分。有没有采集器用 `has_collector("<框架>")` 查。
运行器不给每个试次建目录时（把一次运行的全部试次写进同一个文件，例：τ-bench 2 的 `results.json`），由评测的 worker 为每个试次建一个目录，
  里面放一份指回原生文件的 `trial.json`（写明 `runner`、`model`、`results` 相对路径、`simulation` 的 id 或 `index`），再对它调用 `record_trial()`。

## 2. 接入新 Harness

1. 新增一个采集器文件 `tools/collectors/<框架>.py`，不改 `tools/metrics.py`（那个文件随版本更新，本地改过会在更新时冲突）：

   ```python
   from pathlib import Path

   from tools.metrics import RawUsage, _int, _read_json_safe

   #: 这个采集器对应的执行框架：运行声明里的标识、或 record_trial(harness=...) 传的名字，经 harness_key() 归一后的键。
   HARNESS = "sample"


   def collect(trial_dir: Path) -> RawUsage:
       """读这个试次目录，返回原始用量；读不出来时抛异常。"""
       ...
   ```

   文件放进去就自动加载，不用重启。写的时候：
   - 优先读取完整保留逐轮 `usage` 的会话日志；
   - 如实填写原始 token 与两个口径开关：`input_includes_cached`、`output_includes_reasoning`（可选填 `raw_total_tokens` 供守恒校验）；
   - `tool_calls` 按唯一 `tool_call_id` 计数；
   - 归一化与美元计价由 `extract_trial()` 自动完成。
   - 框架标识先经 `harness_key()` 按名字归一（含 codex、deepseek、dsh、opencode、tau2 的归到已有的键），所以标识不同、输出相同的框架共用一个采集器；新采集器的 `HARNESS` 不要用这类名字。
   - 不传 `harness` 时 `detect_meta()` 从试次目录里认框架：`trial.json` 的 `runner`、`result.json` 的 `agent` 等写了框架名就行；认不出就在 `record_trial()` 里传 `harness=`。

   文件加载不了（有语法错误、缺依赖、`HARNESS` 和已有的重复）不拖累别的采集器，原因由 `collector_problems()` 报出来，Studio「接入评测」的待办里也会列出；改好后自动重新加载。
2. 补上模型的美元单价（USD / 1M tokens：`input`、`cache_read`、`cache_write`、`output`）：写进 `configs/pricing.local.yaml`（不进 Git，没有就新建，写法同 `pricing.yaml`），
   加载时它叠在 `pricing.yaml` 之上，不用去改 `pricing.yaml`。价格要有来源，见下面的验收一节。

## 3. 验收（必做）

选 1 个已完成的真实试次执行：

```bash
python3 -B -m tools.metrics verify <trial_dir>
python3 -B -m tools.metrics record <trial_dir>
python3 -B -m tools.metrics summarize <batch_dir> --compute-missing
```

模型在单价表里没有单价时只有 `pricing_hit` 不通过、`cost_usd` 是 `null`：价格要有来源——请用户给，或联网查官方价格，
写进 `configs/pricing.local.yaml` 的 `models`（不进 Git，写法同 `pricing.yaml`）并在注释里写明来源和日期；模型名是网关上的别名时，先问清它对应哪个官方模型；查不到时保持 null，不要估一个填上。

`verify` 返回 `"passed": true`（退出码 `0`）即完成接入，依次确认：`non_empty`（非空）、`conservation`（四项正交守恒）、`tool_calls_cross_check`（工具调用与轨迹一致）、`pricing_hit`（命中单价且得出正成本）。

## 现有 Harness 口径速查

| Harness | 主数据源 | `input_includes_cached` | `output_includes_reasoning` |
| --- | --- | --- | --- |
| `deepseek-harness` | `agent/dsh-home/sessions/*/*/session.v4.jsonl.zstd` | `False` | `True` |
| `codex` | `agent/**/rollout-*.jsonl` 或 `agent/codex-context.jsonl` | `True` | `True` |
| `opencode`（WorkBuddy） | `agent/oc-output.txt` | `False` | `False` |
| `opencode`（SkillsBench） | `result.json` (`agent_result`) | `False` | 自动按 `total_tokens` 判定 |
| `tau2`（τ-bench 2） | `trial.json` 指回的 `results.json` 里被测 Agent 回复的 `raw_data.usage` | `True` | `True` |
| `rrsi-terminus2`（Terminus-2） | `result.json` (`agent_result`) | `True` | `True` |
