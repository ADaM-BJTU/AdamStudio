"""Terminal-Bench 2.1 的评测适配器包：对外只导出 TerminalBench21Adapter，其余模块都是它的内部实现。

registry.BUILTIN 以 "terminal_bench.TerminalBench21Adapter" 登记这里。
包内模块按在哪里运行分三类：

- adapter.py 运行在调用方进程（Studio 后端，或 python -m env_interface），
    只读清单和 JSON 记录；它直接用到的 spec.py、budgets.py、profiles.py、guides.py、artifacts.py 也在这一侧。
- worker.py 是任务包解释器的子进程入口，把动作分派给 service.py（题包与分支的同步动作）、runner.py（提交评测）、评测自带的网页服务和它自己的 check()。
- 评测的执行侧：runner.py 用评测自己的 Harbor 解释器在后台跑 Harbor，并启动宿主机上的 codex_relay.py；
  codex_acp.py 与 rrsi_agent.py 由 Harbor 当作智能体类导入；terminal_mcp.py 被挂进题目容器。
  results.py 的 collect_results() 由 runner 汇总评分，其余函数供评测自带的网页服务读取运行产物。

这些模块都依赖评测目录 <项目根>/benchmarks/terminal-bench-2.1/ 下的题包、Harbor 运行时和 output/。
"""
from .adapter import TerminalBench21Adapter

__all__ = ["TerminalBench21Adapter"]
