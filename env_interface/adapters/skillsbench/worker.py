"""SkillsBench 的后台 worker：执行原生命令并保存最终运行状态。

SkillsBenchService.run 正式提交时以独立会话启动本模块（python -B -m env_interface.adapters.skillsbench.worker <运行目录> <命令…>），
  它的 stdout/stderr 落在运行目录的 launch.log。
worker 只在 output/runs/<run_id>/ 里读写：
把 run.json 的状态从 queued 改为 running，命令结束后读评分并写成 completed 或 error。
评分由 results.py 的 read_trial 从 BenchFlow 写出的 result.json 里取；评分读回之后为这个试次写出效率指标（record_metrics，协议见 tools/metrics.py）。
上游是 core.runs.submit，下游是评测的入口脚本 run_skillbench。

worker 只执行这一条命令，不重试，也不解析命令的输出：终态只取决于命令的退出码和 BenchFlow 是否写下了 result.json。
评测中心每隔 3 秒轮询一次 status()，看到 completed 或 error 就停止等待。
"""
from pathlib import Path
import subprocess
import sys

from tools.metrics import record_trial

from ...core.runs import finish
from .results import read_trial
from tools.records import read_json, write_json


def main(directory: Path, command: list[str]) -> None:
    """后台子进程入口：将 run.json 置为 running，执行原生命令，结束后读取评分并写回终态。

    directory 是运行目录 output/runs/<run_id>/，command 是要执行的原生命令（run_skillbench 及其参数），阻塞执行到命令退出。
    之后在 directory/native 下按 run.json 里的 branch_id 找评分，按结果写终态：
    - 找到评分且没有 error：状态记 completed，reward、result_path、tests 一并写进 run.json；
    - 有 error（BenchFlow 在 result.json 里记下的 Agent 或 verifier 异常）：状态记 error；
    - 命令退出码非零而 BenchFlow 没有记下 error（脚本启动失败，根本没写 result.json）：状态记 error，并把错误补成 'SkillsBench 退出码 <码>'。
      这样一次没跑起来的提交不会留下 status 仍是 running 的记录。
    读 run.json 或评分文件时出的 OSError / ValueError（例如 result.json 只写了一半）同样把状态记为 error，再把异常抛出去；其他异常原样向上传，
      run.json 停在 running。

    例：命令以退出码 2 结束、native/ 下没有该分支的 result.json 时，run.json 的 status 是 error，error 是 'SkillsBench 退出码 2'，
      reward 是 None。
    """
    record = read_json(directory / "run.json")
    record["status"] = "running"
    write_json(directory / "run.json", record)
    try:
        process = subprocess.run(command)
        result = read_trial(directory / "native", record["branch_id"])
        if process.returncode and not result["error"]:
            result["error"] = f"SkillsBench 退出码 {process.returncode}"
        record_metrics(result.get("result_path"))
        finish(directory, record, "error" if result["error"] else "completed", **result)
    except (OSError, ValueError) as exc:
        finish(directory, record, "error", error=str(exc))
        raise


def record_metrics(result_path):
    """试次结束后写出它的效率指标（<试次目录>/metrics.json）；写不出来只打印一行原因（进 launch.log），不影响评分。

    result_path 是 read_trial() 命中的 result.json。协议、采集器和计价在 tools/metrics.py，record_trial() 按试次目录里的文件认执行框架。
    例：试次 3d-scan-calc-original__71741dad 结束后，它的目录下多一份 metrics.json（harness 是 opencode，用量取自 result.json 的 agent_result）。
    """
    if not result_path:
        return
    try:
        record_trial(Path(result_path).parent)
    except Exception as exc:
        print(f"效率指标未写出：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2:])
