"""DeepSeek Harness（dsh）：通过 ACP 接入评测的智能体框架，声明里的 root 指向它的上游工程。

"ACP"（Agent Client Protocol）是评测与智能体之间的一套协议：评测的运行器充当客户端，智能体进程充当服务端，双方通过标准输入输出交换 JSON-RPC 消息。

本框架的上游工程在 harnesses/deepseek/upstream/（一个 Node 工程，不进 Git）。
声明里 root 指向它，harnesses.upstream('deepseek') 返回的就是这个目录。

标识 'deepseek-harness' 会写进运行记录，Terminal-Bench 的运行器按它选择用 ACP 方式启动智能体。
模型清单、预算策略和凭据不属于框架，写在评测的运行声明里（Terminal-Bench 读 benchmarks/terminal-bench-2.1/config.acp.json 的 deepseek 一节）。
"""
from pathlib import Path

from ..contract import Harness

PROFILE = Harness(harness="deepseek-harness", label="DeepSeek Harness", root=Path(__file__).resolve().parent / "upstream")
