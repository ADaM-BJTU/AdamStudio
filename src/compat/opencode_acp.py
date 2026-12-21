"""Run one benchmark task in a local OpenCode2 ACP session."""

import os
from pathlib import Path

from acp import PROTOCOL_VERSION, Client, spawn_agent_process, text_block
from acp.schema import HttpMcpServer, McpServerStdio, StopReason


async def run_opencode(
    opencode_root: str | Path,
    workdir: str | Path,
    task: str,
    *,
    client: Client,
    mcp_servers: list[HttpMcpServer | McpServerStdio] | None = None,
) -> tuple[str, StopReason]:
    """Submit the full task and return the session ID and ACP stop reason."""
    cli = Path(opencode_root).absolute() / "packages" / "cli"
    async with spawn_agent_process(
        client,
        "bun", "run", "--cwd", str(cli), "dev", "acp",
        env=os.environ,
        # Keep CLI logs on stderr and allow ACP events containing screenshots.
        transport_kwargs={"stderr": None, "limit": 16 * 1024 * 1024},
    ) as (agent, _):
        await agent.initialize(protocol_version=PROTOCOL_VERSION)
        session = await agent.new_session(
            cwd=str(Path(workdir).absolute()), mcp_servers=mcp_servers
        )
        # OpenCode owns the tool loop for the entire task.
        result = await agent.prompt(
            session_id=session.session_id, prompt=[text_block(task)]
        )
        return session.session_id, result.stop_reason
