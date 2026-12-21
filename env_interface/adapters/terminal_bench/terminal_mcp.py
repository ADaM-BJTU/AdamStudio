"""题目容器内的 MCP 服务：给 Codex ACP 会话提供一个在容器里执行 shell 命令的工具 terminal_exec。

运行位置：本文件被只读挂进题目容器（/opt/tb21/terminal_mcp.py），由容器内的 ACP 解释器以 stdio 方式启动，登记处见 codex_acp.PackageCodexACP，
  挂载见 runner.EvaluationRunner._prepare_job()。
Codex 自己的 shell 工具不在题目容器里，这个服务让它的命令落在容器里执行，工作目录是 /app。

协议：MCP（Model Context Protocol，模型调用外部工具的协议）经 stdio 传输，消息是 JSON-RPC 2.0，每行一个，从 stdin 读、向 stdout 写。
只处理 initialize、ping、tools/list、tools/call 四类请求；tools/list 只列出 terminal_exec 一个工具，tools/call 只接受 terminal_exec。
notifications/initialized 是通知，不回复；其余带 id 的请求回 -32601 Method not found。

terminal_exec 的参数是 {"command": "<shell 命令>"}，在 /app 下用 shell 执行，超时 300 秒；结果的 content 是一段文本，
  依次写出 exit_code、stdout、stderr，退出码非 0 时 isError 为 True。
"""
import json
import subprocess
import sys


# tools/list 返回的工具定义：只有一个必填参数 command（要执行的 shell 命令）。
TOOL = {
    "name": "terminal_exec",
    "description": (
        "Execute a shell command in the Terminal-Bench task container, with /app "
        "as the working directory. Use this tool to inspect task files, edit "
        "deliverables, run task commands, and verify results."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command to run in /app."},
        },
        "required": ["command"],
        "additionalProperties": False,
    },
}


def response(message_id, result=None, error=None):
    """向 stdout 写一行 JSON-RPC 响应：给了 error 就写 error，否则写 result；id 原样带回，没有时是 null。"""
    payload = {"jsonrpc": "2.0", "id": message_id}
    payload["error" if error else "result"] = error or result
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
    sys.stdout.flush()


def call_tool(arguments):
    """执行一次 terminal_exec 调用，返回 MCP 的工具结果。

    command 不是非空字符串时返回 isError=True 的提示；否则在 /app 下用 shell 执行，最长 300 秒，把退出码、stdout、stderr 拼成一段文本返回，
      退出码非 0 时 isError=True。
    例：{"command": "echo hi"} 的文本依次是 exit_code: 0、stdout:（后接 hi）、stderr: 三段。
    超时（subprocess.TimeoutExpired）同样 isError=True，并带上已产生的输出。
    """
    command = arguments.get("command")
    # 参数不合规时不抛异常，而是返回 isError 的工具结果，原因写在文本里。
    if not isinstance(command, str) or not command.strip():
        return {"content": [{"type": "text", "text": "command must be a non-empty string"}],
                "isError": True}
    # shell=True 按 shell 命令执行；cwd 固定是题目容器的工作目录，即 /app。
    try:
        result = subprocess.run(
            command, shell=True, cwd="/app", text=True, capture_output=True, timeout=300,
        )
        text = (
            f"exit_code: {result.returncode}\n"
            f"stdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )
        return {"content": [{"type": "text", "text": text}],
                "isError": result.returncode != 0}
    except subprocess.TimeoutExpired as error:
        # TimeoutExpired 里可能带有超时前已产生的输出；text=True 时它们是 str，保险起见也处理 bytes。
        stdout = error.stdout or ""
        stderr = error.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        return {
            "content": [{"type": "text", "text":
                         f"Command timed out after 300 seconds.\nstdout:\n{stdout}\nstderr:\n{stderr}"}],
            "isError": True,
        }


def handle(message):
    """处理一条 JSON-RPC 消息，按 method 分派；返回 None，响应由 response() 写出。"""
    method = message.get("method")
    message_id = message.get("id")
    # 通知没有 id，不需要回复。
    if method == "notifications/initialized":
        return
    # 协议版本沿用客户端给的值；只声明 tools 一项能力。
    if method == "initialize":
        params = message.get("params") or {}
        response(message_id, {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "terminal-bench-container", "version": "1.0.0"},
        })
        return
    if method == "ping":
        response(message_id, {})
        return
    if method == "tools/list":
        response(message_id, {"tools": [TOOL]})
        return
    if method == "tools/call":
        params = message.get("params") or {}
        # 只认 terminal_exec 一个工具名。
        if params.get("name") != TOOL["name"]:
            response(message_id, error={"code": -32602, "message": "Unknown tool"})
            return
        response(message_id, call_tool(params.get("arguments") or {}))
        return
    # 其余方法：带 id 的是请求，回 Method not found；不带 id 的是通知，不回复。
    if message_id is not None:
        response(message_id, error={"code": -32601, "message": "Method not found"})


def main():
    """服务主循环：逐行读 stdin，解析后交给 handle()。

    消息不是合法 JSON、或处理时抛出 ValueError、TypeError 时不退出：能从解析结果里取到请求 id 就回 -32600，然后继续读下一行。
    stdin 关闭（ACP 会话结束）时循环自然结束。
    """
    for line in sys.stdin:
        try:
            message = json.loads(line)
            handle(message)
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            if isinstance(locals().get("message"), dict) and "id" in message:
                response(message["id"], error={"code": -32600, "message": str(error)})


if __name__ == "__main__":
    main()
