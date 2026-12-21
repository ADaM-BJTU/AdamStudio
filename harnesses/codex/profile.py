"""Codex ACP：以 Agent Client Protocol 接入评测的 Codex 智能体，上游是一个 npm 安装。

"ACP"（Agent Client Protocol）的说明见 harnesses/deepseek/profile.py。
这里的上游不是源码仓库：
harnesses/codex/upstream/ 里只有 package.json、package-lock.json 和 node_modules，
  依赖是 npm 包 @agentclientprotocol/codex-acp（不进 Git）。
声明里 root 指向这个目录，harnesses.upstream('codex') 返回它。

标识 'codex-acp' 会写进运行记录，Terminal-Bench 的运行器按它选择 Codex 的启动配置。
模型清单、预算策略和凭据写在评测的运行声明里（Terminal-Bench 读 benchmarks/terminal-bench-2.1/config.acp.json 的 codex 一节）。
"""
from pathlib import Path

from ..contract import Harness

PROFILE = Harness(harness="codex-acp", label="Codex ACP", root=Path(__file__).resolve().parent / "upstream")
