"""为由子进程执行的原生评测保存运行编号和状态：run.json 的写入，以及按声明的位置找到历史运行。

运行（run）：在一个分支上跑一次评测。
每次运行在评测的 output/ 下有一个目录 <run_id>/，里面的 run.json 记录它属于哪个分支、用什么配置、现在是什么状态。
本模块只管这份记录；真正的评测由适配器在子进程里跑，状态由那个子进程在结束时改写。

一次运行的时间线，三个函数对应三步：
  create_run  建目录、写 run.json（status="queued"）
  submit      用 Popen 在后台启动评测命令，命令的输出追加到 launch.log
  finish      把记录改成终态（completed / error / planned ...），补上 finished_at
dry_run 不经过 submit：create_run 之后直接 finish(..., "planned")。

run_id 由 tools.records.new_id("run") 生成，
  格式是 run-<UTC 时间>-<8 位随机十六进制>：例如 run-20261215T023058-490a0328 是 2026-12-15 02:30:58（UTC）创建的，后缀防止同一秒内的碰撞。

以 Terminal-Bench 的一次运行为例（output/ 相对 benchmarks/terminal-bench-2.1/）：

    output/task-packages/runs/run-20261215T023058-490a0328/
    ├── run.json                              记录：run_id、branch_id、status、config、results ...
    ├── launch.log                            评测子进程的输出
    ├── job-config.json                       Terminal-Bench 的作业配置
    └── native/nginx-request-logging__RfVwKta/   一个原生试次：result.json、agent/trajectory.json

run.json 里 create_run 写入的部分，以及适配器随后追加的部分：

    {"run_id": "run-20261215T023058-490a0328",
     "branch_id": "nginx-request-logging-hard-suite-v2.1-interaction",
     "status": "completed",
     "config": {"harness": "rrsi-terminus2", "model": "glm-5.3-flash-workbuddy", "repeats": 1,
                "timeout_sec": 900, "output_tokens": 32768, ...},
     "created_at": "2026-12-15T02:30:58.905715+00:00",
     "path": "<项目根>/benchmarks/terminal-bench-2.1/output/task-packages/runs/run-20261215T023058-490a0328",
     "task_id": ..., "params": ..., "experiment": ..., "harness": ..., "pid": ..., "started_at": ...,
     "results": [...], "summary": {"attempted": 1, "requested": 1, "passed": 0, ...}, "finished_at": ...}

上游是各评测适配器的服务类（adapters/*/service.py、terminal_bench/runner.py）；下游是 tools.records（标识、时间、原子写 JSON）和 subprocess。
"""
from __future__ import annotations

from pathlib import Path
import subprocess

from tools.records import identifier, new_id, now, read_json, write_json


def create_run(output, branch_id, config, **metadata):
    """创建运行目录并写入初始 queued 状态的 run.json；返回 (运行目录, 记录字典)。

    output 是运行目录的父目录（如 <output>/runs），新目录是 <output>/<run_id>/。
    config 是调用方给的运行参数，原样记录。
    metadata 原样进入记录，各评测用它写自己的字段：SkillsBench 传 benchmark="skillsbench-v1.1"，
      Terminal-Bench 传 task_id、params、experiment、harness、results=[]。
    记录里的 path 是运行目录的绝对路径。
    目录用 mkdir(parents=True) 而不带 exist_ok：同一个 run_id 撞上已有目录时抛 FileExistsError，不覆盖旧记录。
    run.json 经 tools.records.write_json 原子写入（先写临时文件再替换），轮询状态的读者不会读到半个 JSON。
    """
    run_id = new_id("run")
    directory = output / run_id
    directory.mkdir(parents=True)
    record = dict(
        metadata,
        run_id=run_id,
        branch_id=branch_id,
        status="queued",
        config=config,
        created_at=now(),
        path=str(directory),
    )
    write_json(directory / "run.json", record)
    return directory, record


def finish(directory, record, status, **details):
    """更新运行记录为终态并落盘；返回更新后的记录。

    status 由调用方给：评测跑完是 completed，出错是 error，dry_run 是 planned。
    details 原样并入记录：dry_run 写 command（本来要执行的命令），出错写 error（异常文本），评测结束后写 results 和 summary。
    记录里已有的字段都保留，所以调用方先在 record 上就地更新（status、pid 等）再调 finish 也可以。
    finished_at 每次调用都会覆盖成当前时间。
    """
    record.update(status=status, finished_at=now(), **details)
    write_json(directory / "run.json", record)
    return record


def submit(directory, record, command, cwd, *, env=None):
    """以后台子进程提交原生评测命令，输出重定向至 launch.log；返回传入的记录（状态仍是 queued）。

    命令用 Popen 启动后立即返回，调用方（Web 请求或命令行）不用等评测跑完：
    - stdin 接 /dev/null；stdout 和 stderr 合并后追加到 launch.log（以 "ab" 打开：同一目录重试时接着写，不覆盖上一次的输出）；
    - start_new_session=True：子进程自成会话，父进程退出或终端关闭不会把它带走；
    - env 不传就用当前环境，评测需要自己的环境变量时在这里给。
    Popen 抛 OSError（例如要执行的程序不存在）时，先把记录改成 error 写盘，再把异常抛给调用方—— 这样一次没启动起来的运行不会永远停在 queued。
    """
    try:
        with (directory / "launch.log").open("ab") as log:
            subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        finish(directory, record, "error", error=str(exc))
        raise
    return record


def locate(roots, run_id):
    """在声明过的运行目录里找到一次运行的目录：现行布局在前，封存的历史运行在后。

    roots 是适配器声明的位置列表，按优先级排列，逐个看 <root>/<run_id>/run.json 是否存在。
    Terminal-Bench 声明 RUNS = ("runs", "task-packages/runs")，适配器传进来的就是两个目录：
      1. <output>/runs/<run_id>/run.json——经 env_interface 提交的运行写在这里（适配器把 TB21_PACK_OUTPUT 指到 output/）；
      2. <output>/task-packages/runs/<run_id>/run.json——任务包自己的入口不设 TB21_PACK_OUTPUT 时，运行写在这里，是封存的历史运行。
    例：找 run-20261215T023058-490a0328 时第一个位置没有文件，第二个位置有，
      返回 <项目根>/benchmarks/terminal-bench-2.1/output/task-packages/runs/run-20261215T023058-490a0328。
    run_id 先经 identifier 校验，不能借它拼出目录之外的路径。
    所有位置都没有时抛 FileNotFoundError（"运行记录不存在：<run_id>"）。
    """
    for root in roots:
        directory = Path(root) / identifier(run_id)
        if (directory / "run.json").is_file():
            return directory
    raise FileNotFoundError(f"运行记录不存在：{run_id}")


def status(output, run_id):
    """按 run_id 读取运行记录：只在 output 这一个目录下找（多个位置的评测自己用 locate）。"""
    return read_json(locate([output], run_id) / "run.json")


#: 试次里可以返回给调用方的字段；提示词、评分细节、命令输出、路径和凭据不在其中。
#: BenchmarkAdapter.results 和评测中心的接口只返回这些字段（另加 tests 里的数值项和 passed），所以改这个元组就是改对外的接口。
PUBLIC_FIELDS = ("trial", "reward", "error", "steps", "tool_calls", "input_tokens", "output_tokens",
                 "started_at", "finished_at", "receipts")


def passed(result: dict) -> bool | None:
    """得 1 分为通过；出错或缺失评分的试次无效。

    返回 True（reward == 1）、False（reward 是别的数）或 None：试次带 error，或 reward 不是数值。
    例：passed({'reward': 1.0}) 是 True，passed({'reward': 0.0}) 是 False，
      passed({'reward': 0.0, 'error': 'AgentTimeoutError'}) 是 None。
    """
    reward = result.get("reward")
    if result.get("error") or type(reward) not in (int, float):
        return None
    return reward == 1


def public_result(result: dict) -> dict:
    """只保留可公开的字段，并给出通过与否。

    返回的字典固定有 PUBLIC_FIELDS 里的十个键（试次记录里没有的键补 None），再加 tests 和 passed。
    tests 只保留值是 int 或 float 的项：Harbor 的测试统计是 {'tests': 3, 'passed': 1, 'failed': 1, ...}，嵌套的对象和列表不往外给。
    """
    row = {key: result.get(key) for key in PUBLIC_FIELDS}
    row["tests"] = {key: value for key, value in (result.get("tests") or {}).items()
                    if isinstance(value, (int, float))}
    row["passed"] = passed(result)
    return row


def trials(record: dict) -> list[dict]:
    """把运行记录归一成公开试次列表；单记录形状的评测合成一个试次。

    run.json 有两种形状：
    - 有 results 列表（Terminal-Bench）：每个元素是一个原生试次的记录，逐项过 public_result。
      例：run-20261215T023058-490a0328 的 results[0] 含 trial='nginx-request-logging__RfVwKta'、reward=0.0、error='AgentTimeoutError'、steps=32、tool_calls=35，
        整理后是
      {'trial': 'nginx-request-logging__RfVwKta', 'reward': 0.0, 'error': 'AgentTimeoutError', 'steps': 32,
       'tool_calls': 35, 'input_tokens': 601763, 'output_tokens': 32062, 'receipts': [...], 'tests': {...},
       'started_at': '2026-12-15T02:31:01.644685Z', 'finished_at': '2026-12-15T02:46:40.500729Z',
       'passed': None}；
    - 没有 results（WorkBuddy、SkillsBench）：整份记录就是一个试次，trial 用 run_id 代替。
      例：WorkBuddy 的 run-20261215T145957-c68b35ec 记录里有 reward=1.0、tests_passed=12、tests_total=12，
      合成的试次是 {'trial': 'run-20261215T145957-c68b35ec', 'reward': 1.0, 'tests': {'tests': 12, 'passed': 12},
      'started_at': 记录的 created_at, 'finished_at': 记录的 finished_at, 'passed': True, ...}。
    """
    rows = record.get("results")
    if not isinstance(rows, list):
        tests = record.get("tests") or {}
        if record.get("tests_total") is not None:
            # 记录只有 tests_passed / tests_total 两个数时，整理成和 Harbor 试次一样的 {tests, passed} 形状。
            tests = dict(tests=record["tests_total"], passed=record.get("tests_passed"))
        error = record.get("error")
        rows = [dict(trial=record["run_id"], reward=record.get("reward"), tests=tests,
                     # 原生异常文本可能带路径，只返回类别。
                     # 例如 WorkBuddy 的 run-20261126T071941-cf4eaae6 的 error 是 "Expecting value: line 1 column 1 (char 0)"，
                       # 对外只给 'ExecutionError'。
                     error=("AgentTimeoutError" if "AgentTimeoutError" in str(error) else "ExecutionError") if error else None,
                     steps=record.get("steps"), tool_calls=record.get("tool_calls"),
                     # 还没开始的试次没有 started_at，用创建时间代替。
                     started_at=record.get("started_at") or record.get("created_at"),
                     finished_at=record.get("finished_at"))]
    return [public_result(row) for row in rows]
