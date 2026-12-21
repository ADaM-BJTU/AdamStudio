"""执行框架的采集器，一个框架一个文件：tools/collectors/<框架>.py。

这里不导入任何文件：tools/metrics.py 导入时逐个加载它们（sync_collectors），运行中新增、改动的文件也会跟上，不用重启。
接入一个新的执行框架（例：某个评测自带的原生运行器）只往这里加文件，不改 tools/metrics.py——
那个文件随版本更新，带着本地改动就会和更新冲突。

一个采集器文件写两样：

    from pathlib import Path

    from tools.metrics import RawUsage, _int, _read_json_safe

    #: 这个采集器对应的执行框架：运行声明里的框架标识、或 record_trial(harness=...) 传的名字，经 harness_key() 归一后的键。
    HARNESS = "sample"

    def collect(trial_dir: Path) -> RawUsage:
        \"\"\"读这个试次目录，返回原始用量；读不出来时抛异常，extract_trial() 会原样报出来。\"\"\"
        ...

- 文件名随意（框架名里有连字符等字符，做不了模块名），以 HARNESS 为准；名字里含 deepseek、dsh、codex、opencode、tau2 的会归到已有的内置框架，
  这种名字不能用作新采集器的 HARNESS。
- 优先读取完整保留逐轮 usage 的会话日志；如实填写原始 token 与两个口径开关（input_includes_cached、output_includes_reasoning），
  可选填 raw_total_tokens 供守恒校验；tool_calls 按唯一 tool_call_id 计数；归一化与美元计价由 extract_trial() 自动完成。
  口径与验收步骤见 .opencode/skills/metrics-onboarding。
- 模型的单价不写在这里：本机网关上的别名写进 configs/pricing.local.yaml（不进 Git）。
- 一个文件加载不了（有语法错误、缺依赖、HARNESS 和已有的采集器重复）不拖累其它的：原因由 tools.metrics.collector_problems() 报出来，
  Studio「接入评测」的待办里会列出，改好后自动重新加载。
"""
