"""在每次运行的补丁中设置 DSH 的窗口、输出预算和推理强度。"""

import json

from tb21_acp.deepseek_agent import DeepSeekACP


class BudgetedDeepSeekACP(DeepSeekACP):
    def __init__(self, *args, context_window, reasoning_effort, **kwargs):
        self._context_window = context_window
        self._reasoning_effort = reasoning_effort
        super().__init__(*args, **kwargs)

    async def install(self, environment):
        await super().install(environment)
        # 使用 DSH 原生插件字段，预算值同时写进本次运行日志。
        patch = self.logs_dir / "dsh-acp.patch.yml"
        patch.write_text(
            patch.read_text().rstrip()
            + "\n\n- id: llm-deepseek\n  config:\n"
            + f"    defaultContextWindow: {self._context_window}\n"
            + f"    maxTokens: {self._output_tokens}\n"
            + f"    reasoningEffort: {self._reasoning_effort}\n"
            + "    thinking: enabled\n"
            + "    models:\n"
            + f"      - id: {self.model_name.split('/', 1)[-1]}\n"
            + f"        contextWindow: {self._context_window}\n"
            + f"        maxTokens: {self._output_tokens}\n"
            + "\n- id: compaction-basic\n  config:\n    auto: false\n"
        )
        await environment.upload_file(patch, "/logs/agent/dsh-acp.patch.yml")
        (self.logs_dir / "budget-config.json").write_text(json.dumps({
            "context_window": self._context_window,
            "output_tokens": self._output_tokens,
            "reasoning_effort": self._reasoning_effort,
            "automatic_compaction": False,
        }, indent=2) + "\n")
