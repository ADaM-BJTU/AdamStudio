"""复用 WorkBuddy 轨迹和执行逻辑，按 v2 的时限在容器销毁前捕获补丁。"""
import shlex

from workbuddy_bench.agents.codex_agent import CodexAgent
from workbuddy_bench.agents.dsh_agent import DshAgent
from workbuddy_bench.agents.oc_agent import OcAgent


class CapturePatch:
    async def exec_as_agent(self, environment, command, **kwargs):
        # 在容器内计时，给最后一次 git diff 和轨迹落盘预留一分钟。
        if " --json " in command or "opencode run --standalone " in command:
            command = "timeout -k 30 2940 bash -o pipefail -c " + shlex.quote(command)
        return await super().exec_as_agent(environment, command=command, **kwargs)

    async def run(self, instruction, environment, context):
        try:
            await super().run(instruction, environment, context)
        finally:
            # 与上游 locked agent 一样纳入新增文件，保留空补丁作为有效提交。
            await self.exec_as_root(environment, command=(
                "set -e; cd /app 2>/dev/null || cd /testbed; "
                "git add -A; git diff --cached > /logs/agent/model.patch"
            ))


class OpenCode(CapturePatch, OcAgent):
    async def install(self, environment):
        # 两个程序在容器启动时已只读挂载，安装阶段只检查工具版本。
        await self.exec_as_root(environment, command=(
            f'test "$(opencode --version)" = "opencode v{self._oc_version}" && rg --version'
        ))


class DeepSeek(CapturePatch, DshAgent):
    def _resolve_runtime_env(self):
        env = super()._resolve_runtime_env()
        env.update(DEEPSEEK_BASE_URL="http://127.0.0.1:8317", DEEPSEEK_API_KEY="relay",
                   DSH_MODEL=self.model_name)
        return env


class Codex(CapturePatch, CodexAgent):
    def _resolve_runtime_config(self):
        cfg = super()._resolve_runtime_config()
        cfg.update(api_key="relay", auth_mode="api_key", model=self.model_name, web_search="disabled",
                   base_url="http://127.0.0.1:8317/v1")
        return cfg
