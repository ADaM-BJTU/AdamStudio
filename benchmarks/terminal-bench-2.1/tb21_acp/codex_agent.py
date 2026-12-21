"""在 Harbor 的题目容器里启动共享 Codex ACP。"""
from pathlib import Path
import shlex

from harbor.agents.installed import acp as harbor_acp

from .runner import build_runner


class CodexACP(harbor_acp.AcpAgent):
    def __init__(self, *args, codex_root, node, acp_python, context_window=None,
                 upstream=None, output_tokens=None, **kwargs):
        self._output_tokens = output_tokens
        self._context_window = context_window
        self._upstream = upstream
        self._acp_python = acp_python
        self._entrypoint = Path(codex_root) / "node_modules/.bin/codex-acp"
        self._node = node
        self._RUNNER_VENV_PATH = str(Path(acp_python).parent.parent)
        entry = {
            "id": "codex-acp", "name": "Codex ACP", "version": "2.13.0",
            "description": "AdamHarness shared Codex ACP",
            "distribution": {"npx": {"package": "@agentclientprotocol/codex-acp", "args": []}},
        }
        super().__init__(*args, registry_entry=entry, permission_mode="allow",
                         auth_policy="disabled", **kwargs)

    async def install(self, environment):
        # 复用 Terminal-Bench 的容器下载源和 Harbor 的 ACP 轨迹客户端。
        result = await environment.exec("sh /opt/tb21/scripts/setup-container-sources.sh")
        (self.logs_dir / "download-setup.txt").write_text(
            (result.stdout or "") + (result.stderr or ""))
        if result.return_code:
            raise RuntimeError("容器下载源设置失败，见 download-setup.txt")

        self._selected_distribution_kind = "local-source"
        launcher = self.logs_dir / "acp-launch.sh"
        arguments = [self._node, str(self._entrypoint)]
        if self._context_window is not None:
            remote = "/installed-agent/codex-budget.py"
            await environment.upload_file(Path(__file__).with_name("codex_budget.py"), remote)
            arguments = [
                self._acp_python, remote, "--window", str(self._context_window),
                *(["--output-tokens", str(self._output_tokens)] if self._output_tokens is not None else []),
                "--upstream", self._upstream, "--", *arguments,
            ]
        command = shlex.join(arguments)
        # Codex app-server 要求运行目录在启动前存在。
        launcher.write_text(
            '#!/bin/sh\nset -eu\nmkdir -p "$CODEX_HOME"\n' + f"exec {command}\n")
        await environment.upload_file(launcher, self._LAUNCHER_REMOTE_PATH)
        runner = build_runner(Path(harbor_acp.__file__).with_name("acp_runner.py"),
                              self.logs_dir / "acp-runner.py",
                              model_via_env=True, model_env="CODEX_CONFIG")
        await environment.upload_file(runner, self._RUNNER_REMOTE_PATH)
        await environment.exec(f"chmod +x {self._LAUNCHER_REMOTE_PATH}")

    async def run(self, instruction, environment, context):
        await super().run(instruction, environment, context)
        summary = self._load_summary()
        if not summary or summary.get("error"):
            raise RuntimeError(f"Codex ACP 会话失败，见 {self._SUMMARY_FILENAME}")
