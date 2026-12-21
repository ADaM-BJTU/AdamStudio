"""Run the pinned OpenCode v2 CLI and retain Harbor's native trajectory parser."""
import shlex

from harbor.agents.installed.base import NonZeroAgentExitCodeError, with_prompt_template
from harbor.agents.installed.opencode import OpenCode
from .local_opencode import install_opencode, opencode_version


class LocalOpenCode(OpenCode):
    def __init__(self, *args, version=None, variant=None, **kwargs):
        pinned = opencode_version()
        if version and version != pinned:
            raise ValueError(f"OpenCode is pinned to {pinned}. Received {version}.")
        self._variant = variant
        super().__init__(*args, version=pinned, **kwargs)

    def get_version_command(self):
        return "opencode --version | sed 's/^opencode v//'"

    async def install(self, environment):
        await install_opencode(environment, self._version)

    @with_prompt_template
    async def run(self, instruction, environment, context):
        self._instruction = instruction
        if not self.model_name or "/" not in self.model_name:
            raise ValueError("Model name must be in the format provider/model_name")

        # Harbor keeps the session state, configuration, and Skills in their usual trial paths.
        env = dict(self.model_connection.env, OPENCODE_FAKE_VCS="git",
                   XDG_DATA_HOME="/logs/agent/opencode/xdg-data",
                   XDG_STATE_HOME="/logs/agent/opencode/xdg-state",
                   OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_AUTOUPDATE="1")
        for command in (self._build_register_skills_command(), self._build_register_config_command()):
            if command:
                await self.exec_as_agent(environment, command=command, env=env)

        # OpenCode v2 takes the reasoning variant as part of --model.
        model = f"{self.model_name}#{self._variant}" if self._variant else self.model_name
        resume = "--continue " if self._resume else ""
        result = await self.exec_as_agent(
            environment, env=env, command=(
                "opencode run --standalone --format=json --thinking --auto "
                f"--model {shlex.quote(model)} {resume}-- {shlex.quote(instruction)} "
                "</dev/null > /logs/agent/opencode.txt 2>&1"
            ),
        )
        if messages := self._error_messages():
            raise NonZeroAgentExitCodeError("OpenCode emitted error event(s): " + "; ".join(messages[:3]))
        if result.return_code:
            raise NonZeroAgentExitCodeError(f"OpenCode exited with status {result.return_code}")
