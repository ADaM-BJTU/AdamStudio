# OpenCode2 ACP 接入

调用 `run_opencode()` 提交整道题。它从调用方指定的本机源码运行 `bun run --cwd <CLI 目录> dev acp`，使用标准 ACP stdio 创建会话。OpenCode 自己调用工具并推进任务，评测方在这轮结束后调用原生评分。

## 调用接口

把 AdamHarness 的 `src` 加入评测进程的 Python 模块搜索路径，从 `compat.opencode_acp` 导入 `run_opencode`。Python 依赖为 `agent-client-protocol`（已用 0.10.1 验证）。运行环境需要 `PATH` 上的 `bun` 和已准备好依赖的 OpenCode2 源码仓库。模型和凭据由 OpenCode 的配置及调用进程的环境变量提供。

| 参数 | 由评测方传入 |
| --- | --- |
| `opencode_root` | 本机 OpenCode2 源码仓库根目录。模块从其中的 `packages/cli` 启动。 |
| `workdir` | 本题的工作目录，OpenCode 在这里创建会话。 |
| `task` | 整道题的文本，包括必要的工具使用说明。 |
| `client` | 实现 ACP 客户端回调的对象，负责接收轨迹事件和处理权限请求。 |
| `mcp_servers` | 可选的工具服务列表，元素使用 ACP SDK 的 `HttpMcpServer` 或 `McpServerStdio`。OpenCode 在会话内连接这些工具。 |

函数返回 `(session_id, stop_reason)`。保存 `session_id` 可以关联原生会话与评测记录。`stop_reason` 记录 ACP 回合结束原因，任务得分由评测方调用原生评分获得。评测方也可以用 `asyncio.timeout()` 设置每题的时间上限。

## 题目工作目录与工具

把下例的 `task-workdir/` 作为 `workdir` 传给 `run_opencode()`。OpenCode 会从这里加载项目配置和 Skill。

```text
task-workdir/
├── opencode.json
└── .opencode/
    └── skills/
        └── mobile-ui/
            └── SKILL.md
```

有 Skill 时，把完整 Skill 目录放到 `.opencode/skills/` 下，保留 `SKILL.md` 和它引用的文件。题目要求使用某个 Skill 时，可以在题目文本中点名，例如「使用 `mobile-ui` Skill」。

各题共用的 MCP 写入 `opencode.json` 的 `mcp.servers`。下面的地址换成团队自己的固定 MCP 地址。

```json
{
  "mcp": {
    "servers": {
      "shared_tools": { "type": "remote", "url": "http://127.0.0.1:9100/mcp" }
    }
  }
}
```

### 以 MobileGym 为例，动态 MCP

适配代码放在评测入口旁，例如 `benchmarks/mobilegym/opencode_adapter.py`。先启动当前题的手机环境，再把截图、点击、滑动和输入等操作暴露为 MCP 工具。拿到这道题的 MCP 地址后，直接通过 `mcp_servers` 传给本次会话。

```python
from acp.schema import HttpMcpServer
from compat.opencode_acp import run_opencode


async def solve_mobilegym_task(opencode_root, workdir, task, mcp_url, client):
    # mcp_url 指向当前题对应的手机环境。
    phone = HttpMcpServer(type="http", name="mobilegym", url=mcp_url, headers=[])
    return await run_opencode(
        opencode_root, workdir, task, client=client, mcp_servers=[phone]
    )
```

OpenCode 需要观察手机或执行动作时自行调用 MCP。保持手机环境到原生评分完成，评分读取同一个环境的终态。