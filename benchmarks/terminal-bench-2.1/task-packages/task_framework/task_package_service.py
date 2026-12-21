"""供现有批处理和网页共用的 Terminal-Bench 分支服务。"""
from env_interface.adapters.terminal_bench.service import TerminalBenchService as TaskPackageService

api = TaskPackageService()
