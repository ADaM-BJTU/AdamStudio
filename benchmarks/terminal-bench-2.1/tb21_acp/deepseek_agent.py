"""从团队共享的 DeepSeek CLI 启动 Harbor ACP 会话。"""
from pathlib import Path
import shlex

from harbor.agents.installed.acp import AcpAgent

from .runner import build_runner


class DeepSeekACP(AcpAgent):
    def __init__(self, *args, deepseek_root, node, acp_python, output_tokens, **kwargs):
        self._deepseek_root = Path(deepseek_root)
        self._node = node
        self._output_tokens = output_tokens
        self._RUNNER_VENV_PATH = str(Path(acp_python).parent.parent)
        entry = {
            "id": "deepseek-harness", "name": "DeepSeek Harness ACP",
            "version": "0.2.3-alpha.3", "description": "AdamHarness shared DeepSeek CLI",
            "distribution": {"npx": {"package": "@deepseek-ai/dsh", "args": []}},
        }
        super().__init__(*args, registry_entry=entry, permission_mode="allow",
                         auth_policy="disabled", **kwargs)

    async def install(self, environment):
        # 继续使用按题目容器设置下载源的入口。
        result = await environment.exec("sh /opt/tb21/scripts/setup-container-sources.sh")
        (self.logs_dir / "download-setup.txt").write_text((result.stdout or "") + (result.stderr or ""))
        if result.return_code:
            raise RuntimeError("容器下载源设置失败，见 download-setup.txt")

        self._selected_distribution_kind = "local-source"
        patch = self.logs_dir / "dsh-acp.patch.yml"
        shared = (self._deepseek_root / "dsh-acp.patch.yml").read_text()
        # 每次运行自己的补丁同时保留共享 ACP 模型规则和 Messages 输出上限。
        patch.write_text(shared.rstrip() + f"\n\n- id: llm-deepseek\n  config:\n    maxTokens: {self._output_tokens}\n")
        remote_patch = "/logs/agent/dsh-acp.patch.yml"
        await environment.upload_file(patch, remote_patch)
        launcher = self.logs_dir / "acp-launch.sh"
        command = [self._node, str(self._deepseek_root / "apps/cli/lib/bin.js"),
                   "--profile", "acp", "--patch", remote_patch]
        launcher.write_text("#!/bin/sh\nset -eu\nexec " + shlex.join(command) + "\n")
        await environment.upload_file(launcher, self._LAUNCHER_REMOTE_PATH)

        import harbor.agents.installed.acp as native_acp

        runner = build_runner(Path(native_acp.__file__).with_name("acp_runner.py"),
                              self.logs_dir / "acp-runner.py", model_via_env=True)
        await environment.upload_file(runner, self._RUNNER_REMOTE_PATH)
        await environment.exec(f"chmod +x {self._LAUNCHER_REMOTE_PATH}")

    async def run(self, instruction, environment, context):
        await super().run(instruction, environment, context)
        summary = self._load_summary()
        if not summary or summary.get("error"):
            raise RuntimeError(f"DeepSeek ACP 会话失败，见 {self._SUMMARY_FILENAME}")
