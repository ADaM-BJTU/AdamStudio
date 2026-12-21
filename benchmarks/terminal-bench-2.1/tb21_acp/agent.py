"""Launch the existing shared OpenCode2 with a benchmark-local ACP client."""
import json
from pathlib import Path
import shlex

from harbor.agents.installed.acp import AcpAgent

from .runner import build_runner


class LocalSourceACP(AcpAgent):
    def __init__(self, *args, opencode_config, opencode_root, bun, acp_python, **kwargs):
        # Harbor supplies sessions, tool events, timeouts and trajectory conversion.
        entry = {
            "id": "tb21-opencode2-acp", "name": "Terminal-Bench OpenCode2 ACP",
            "version": "2.3.0", "description": "Local source with benchmark ACP reader limit",
            "distribution": {"npx": {"package": "opencode-ai", "args": ["acp"]}},
        }
        self._local_config = opencode_config
        self._source_root = Path(opencode_root)
        self._bun = bun
        self._RUNNER_VENV_PATH = str(Path(acp_python).parent.parent)
        super().__init__(*args, registry_entry=entry, permission_mode="allow",
                         auth_policy="disabled", **kwargs)

    async def install(self, environment):
        # Configure the task container before OpenCode starts installing tools.
        result = await environment.exec("sh /opt/tb21/scripts/setup-container-sources.sh")
        (self.logs_dir / "download-setup.txt").write_text(
            (result.stdout or "") + (result.stderr or ""))
        if result.return_code:
            raise RuntimeError("Container download setup failed; see download-setup.txt")
        # Source, Bun and Python are already installed and mounted read-only.
        self._selected_distribution_kind = "local-source"
        launcher = self.logs_dir / "acp-launch.sh"
        launcher.write_text(
            "#!/bin/sh\nset -eu\n"
            f"exec {shlex.quote(self._bun)} run --cwd "
            f"{shlex.quote(str(self._source_root / 'packages/cli'))} src/index.ts acp\n"
        )
        await environment.upload_file(launcher, self._LAUNCHER_REMOTE_PATH)
        import harbor.agents.installed.acp as native_acp

        patched = build_runner(Path(native_acp.__file__).with_name("acp_runner.py"),
                               self.logs_dir / "acp-runner.py")
        await environment.upload_file(patched, self._RUNNER_REMOTE_PATH)
        await environment.exec(f"chmod +x {self._LAUNCHER_REMOTE_PATH}")

    async def run(self, instruction, environment, context):
        # This runtime copy is derived from shared opencode.jsonc.
        config = self.logs_dir / "opencode.json"
        config.write_text(json.dumps(self._local_config, ensure_ascii=False))
        await environment.upload_file(config, "/logs/agent/opencode.json")
        await super().run(instruction, environment, context)
        summary = self._load_summary() or {}
        if summary.get("error"):
            raise RuntimeError("ACP session error: " + json.dumps(summary["error"]))
