"""Terminal-Bench 任务包解释器的子进程入口：adapter._call() 起的那个进程从这里开始执行。

调用方进程里没有题包依赖，所以需要题包代码的动作都在 task-packages/.venv 里执行。
Harbor 是评测自己的运行器，负责创建题目容器、运行智能体、执行评分并写出 result.json，它装在另一个解释器里（config.acp.json 的 harbor_python 指向的那个），
  后台评测由本模块再用那个解释器起一个子进程。
本模块因此处在两套依赖之间。
命令行固定两个参数：<动作> <JSON 数组形式的参数>，例如

    task-packages/.venv/bin/python -B -m env_interface.adapters.terminal_bench.worker branches '["<题目 ID>"]'

动作分三类：
- execute：后台评测的入口，转给 runner.EvaluationRunner.execute()；
- serve：启动评测自带的题包网页服务（task-packages/server.py）；
- 其余（compose、preview、create、branches、branch、update、delete、acceptance、run、check）：同步动作，
    转给 service.TerminalBenchService 的同名或对应方法，check 用本模块的 check()。

出口约定：成功时 stdout 只打印一行 JSON（返回值），退出码 0。
预期内的拒绝（ValueError、KeyError、OSError）只把一行原因写到 stderr：退出码 2，其中资源不存在是 3、已存在是 4。
其他异常不拦截，保留完整堆栈，按 Python 默认以退出码 1 结束。
adapter._call() 按这个约定把退出码换算成异常。
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

from tools.records import identifier


# PROJECT 是项目根（本文件向上三级），BENCH 是评测目录；与 task_framework.paths 里的同名常量指向同一位置。
PROJECT = Path(__file__).resolve().parents[3]
BENCH = PROJECT / "benchmarks/terminal-bench-2.1"


def configure_paths():
    """把三个目录插到 sys.path 最前面，供之后按需导入的模块使用。

    - PROJECT/src：评测的原题批跑脚本 run-acp.py 以顶层包名 baseline 导入 src/baseline/；
    - BENCH：tb21_acp 包放在评测目录下，没有安装；
    - BENCH/task-packages：题目模块 tasks.<题目 ID>、task_framework 和评测自带的 server 都在这里。

    已经在 sys.path 里的目录不重复插入。
    main() 和 TerminalBenchService.__init__ 都会调用它，所以从哪条路径进来，导入名都一致。
    """
    for folder in (PROJECT / "src", BENCH, BENCH / "task-packages"):
        path = str(folder)
        if path not in sys.path:
            sys.path.insert(0, path)


def check(task_id):
    """核对一道题开跑前的两项前提，返回给界面显示；不拉取镜像，也不启动容器。

    - 镜像：原题 datasets/tasks/<题目 ID>/task.toml 里 environment.docker_image 指定的镜像是否已在本机缓存。
      用 config.acp.json 的 docker_bin 执行 image inspect，退出码为 0 即已缓存。
      评测只跑已缓存的镜像，runner._prepare_job() 里的检查在镜像缺失时直接报错；
    - 数据依赖：pandas 与 pyarrow 能否在任务包解释器里导入，导入失败就是异常。

    返回 {'task_id', 'image', 'image_cached', 'pandas', 'pyarrow', 'acp_python'}。
    """
    import pandas
    import pyarrow
    from tb21_acp.config import execution_env, load_settings

    source = BENCH / "datasets/tasks" / identifier(task_id) / "task.toml"
    image = tomllib.loads(source.read_text())["environment"]["docker_image"]
    settings = load_settings()
    result = subprocess.run([settings["docker_bin"], "image", "inspect", image],
                            env=execution_env(settings), capture_output=True)
    return dict(task_id=task_id, image=image, image_cached=result.returncode == 0,
                pandas=pandas.__version__, pyarrow=pyarrow.__version__,
                acp_python=str(BENCH / "runtime/acp-python/bin/python"))


def main():
    """子进程主体：解析 <动作> <JSON 参数>，按三类动作分派，并按约定写回结果与退出码。"""
    action, payload = sys.argv[1:]
    args = json.loads(payload)
    configure_paths()
    # 第一类：后台评测。
    # 不经 try/except，异常保留堆栈；结果由 execute() 自己写进运行记录。
    if action == "execute":
        from .runner import EvaluationRunner

        # 后台评测在评测目录下运行。
        # 启动命令的工作目录是项目根（为了能按 -m 找到 env_interface），这里切换过去，Harbor 及其子进程继承这个工作目录。
        os.chdir(BENCH)
        EvaluationRunner().execute(*args)
        return
    # 第二类：题包网页服务，阻塞运行；日志直接输出，不经 JSON 出口。
    if action == "serve":
        from server import serve

        serve(*args)
        return
    # 第三类：同步动作。
    # 只有这一类把预期内的拒绝换算成退出码。
    try:
        # check 用本模块的 check()，返回值同样走下面的 JSON 出口。
        if action == "check":
            result = check(*args)
        else:
            from .service import TerminalBenchService

            service = TerminalBenchService()
            # 位置参数来自 adapter 传来的 JSON 数组；带关键字参数的 service 方法在这里用 lambda 改成位置参数。
            methods = {
                "compose": lambda task, params, parent: service.compose(task, params, parent_branch_id=parent),
                "preview": service.preview, "create": service.materialize, "branches": service.branches,
                "branch": service.get_branch,
                "update": lambda branch, params, replace, experiment, recipe: service.update(
                    branch, params, replace=replace, experiment=experiment, recipe=recipe),
                "delete": service.delete, "acceptance": service.acceptance,
                "run": service.run,
            }
            # 未知动作名在这里抛 KeyError，同样按退出码 2 处理。
            result = methods[action](*args)
    except (ValueError, KeyError, OSError) as exc:
        # 预期内的拒绝只用一行原因交代，退出码区分：2 参数或状态不允许，3 资源不存在，4 已存在。
        # 其余异常保留堆栈。
        # FileNotFoundError 与 FileExistsError 都是 OSError 的子类，所以先按具体类型取 3 或 4，取不到才是 2。
        print(str(exc), file=sys.stderr)
        return {FileNotFoundError: 3, FileExistsError: 4}.get(type(exc), 2)
    # 成功的出口：返回值序列化成一行 JSON 写到 stdout，adapter._call() 用 json.loads 读回。
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
