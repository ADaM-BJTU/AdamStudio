"""SWE-bench Pro v2 的后台 worker：执行评测入口的命令，并把评分写回运行记录。

SWEBenchProService.run 正式提交时以独立会话启动本模块（python -B -m env_interface.adapters.swebench_pro.worker <运行目录> <命令…>），
  它的 stdout/stderr 落在运行目录的 launch.log。
命令是 bash run.sh --generate <配置> --config <配置>：评测入口先跑模型解题的 Harbor 作业，再跑官方 verifier 复评的作业，两个作业的试次都写在运行目录下。
worker 只在 output/runs/<run_id>/ 里读写：把 run.json 的状态从 queued 改为 running，命令结束后读评分并写成 completed 或 error；
评分读回之后为解题试次写出效率指标（record_metrics，协议见 tools/metrics.py）。

worker 只执行这一条命令，不重试，也不解析命令的输出：终态只取决于命令的退出码和 Harbor 是否写出了试次。
评测中心每隔几秒轮询一次 status()，看到 completed 或 error 就停止等待。
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from ...core.runs import finish
from . import results as native_results
from .service import REPO_ROOT
from tools.records import now, read_json, write_json


def main(directory: Path, command: list[str]) -> None:
    """后台子进程入口：将 run.json 置为 running，执行命令，结束后读取评分并写回终态。

    directory 是运行目录 output/runs/<run_id>/，command 是评测入口的命令，阻塞执行到命令退出。
    之后在运行目录下配对解题试次与复评试次（results.run_rows），按结果写终态：
    - 有试次：状态记 completed，results 与 summary（attempted、requested、passed、scored）一并写进 run.json；
    - 一个试次都没有：状态记 error，error 写"评测入口退出码 <码>"（命令失败时）或"评测入口没有写出试次"。
      这样一次没跑起来的提交不会留下 status 仍是 running 的记录。
    读 run.json 或试次文件时出的 OSError / ValueError（例如 result.json 只写了一半）同样把状态记为 error，再把异常抛出去。

    例：命令以退出码 2 结束、运行目录下没有任何试次时，run.json 的 status 是 error，error 是 '评测入口退出码 2'，results 是空列表。
    """
    record = read_json(directory / "run.json")
    record.update(status="running", pid=os.getpid(), started_at=now())
    write_json(directory / "run.json", record)
    try:
        process = subprocess.run(command, cwd=REPO_ROOT)
        rows = native_results.run_rows(directory)
        if not rows:
            detail = f"评测入口退出码 {process.returncode}" if process.returncode else "评测入口没有写出试次"
            finish(directory, record, "error", error=detail, results=[])
            return
        # 效率指标写不出来不影响成绩：原因已由 record_metrics 打印（随 launch.log 保留）。
        native_results.record_metrics(directory)
        passed = sum(row.get("error") is None and row.get("reward") == 1 for row in rows)
        finish(directory, record, "completed", results=rows,
               summary={"attempted": len(rows), "requested": 1, "passed": passed, "scored": len(rows)})
    except (OSError, ValueError) as exc:
        finish(directory, record, "error", error=str(exc))
        raise


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2:])
