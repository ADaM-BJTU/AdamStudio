"""Terminal-Bench 任务包用的 Codex ACP 智能体：在评测的 CodexACP 之上加上公开输入上传和容器内的 MCP 服务。

上游是 Harbor：job-config.json 的 agents[0].import_path 指向 PackageCodexACP，Harbor 按它导入本类，在宿主机上实例化，用它驱动题目容器。
两个基类各管一段：
- PackageInputs（评测的 task_framework/acp_agent.py）：install() 的末尾上传分支的公开输入并执行环境探测；
  run() 在交互分支上用同一个 ACP 会话完成两阶段提交；
- CodexACP（评测的 tb21_acp/codex_agent.py）：在容器里启动共享的 codex-acp，经 ACP（Agent Client Protocol）会话驱动它。

本模块自己加两件事。
一是把名为 terminal-bench 的 stdio MCP 服务交给 Harbor 在创建 ACP 会话时传入：MCP（Model Context Protocol）是模型调用外部工具的协议，
  这个服务就是 terminal_mcp.py，在容器里执行命令的工具。
二是在题面前加一段固定说明，告诉模型用 terminal_exec 工具操作容器。
"""
from task_framework.acp_agent import PackageInputs
from tb21_acp.codex_agent import CodexACP


class PackageCodexACP(PackageInputs, CodexACP):
    """任务包的 Codex 智能体：先上传公开输入，再经 ACP 会话让 codex-acp 做题。

    容器里的命令经 terminal-bench MCP 服务（terminal_mcp.py）执行。
    """

    def __init__(self, *args, acp_python, mcp_servers=None, **kwargs):
        """acp_python 是 ACP 解释器在宿主机上的路径，mcp_servers 是 Harbor 传入的任务 MCP 服务列表；其余参数交给基类。"""
        # terminal-bench 的 stdio MCP 服务不靠 Codex 自己的配置启动，而是作为 Harbor 的 mcp_servers 传入：
        # Harbor 的 ACP 运行器把它们放进 session/new 的 mcp_servers，工具从会话创建起就在。
        # 所以这里去掉任务已带的同名服务，再用评测的 ACP 解释器运行容器内的 /opt/tb21/terminal_mcp.py 重新登记一个。
        from harbor.models.task.config import MCPServerConfig

        task_servers = [server for server in (mcp_servers or ())
                        if server.name != "terminal-bench"]
        task_servers.append(
            MCPServerConfig(
                name="terminal-bench",
                transport="stdio",
                command=acp_python,
                args=["/opt/tb21/terminal_mcp.py"],
            )
        )
        super().__init__(*args, acp_python=acp_python, mcp_servers=task_servers, **kwargs)

    async def run(self, instruction, environment, context):
        """在题面前加一段固定的工具使用说明，再交给基类运行 ACP 会话。"""
        # 当前 Codex 可把 MCP 工具放进 functions.exec 的延迟工具列表，说明里交代了被延迟时怎么找到它。
        mcp_instruction = (
            "Use the terminal-bench MCP tool terminal_exec for shell commands and file operations. "
            "If it is deferred, open functions.exec and find it with "
            "text(ALL_TOOLS.filter(tool => tool.name.includes('terminal_exec'))). "
            "Then call the matching tool from functions.exec with "
            "text(await tools[toolName]({command: 'pwd'})), replacing toolName with the listed name. "
            "Use the same tool to carry out the task and write its deliverables.\n\n"
        )
        await super().run(mcp_instruction + instruction, environment, context)
