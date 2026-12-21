"""Studio 批次页用的两个只读查询：一个试次调用过的工具名，以及它的产物文件名与启动问题。

上游是 adapter 的 trial_tools() 与 trial_artifacts()（在调用方进程里运行），下游只读运行目录里的几类文件：
native/<试次>/agent/trajectory.json、native/<试次>/result.json、native/<试次>/artifacts/manifest.json 和 artifacts/ 下的文件。
两个函数返回的内容：

- tools()：工具名序列，只取轨迹里每步 tool_calls 的 function_name。
  例：RRSI 试次是 35 个 'bash_command'，Codex ACP 试次是 26 个 'execute'；
- details()：至多三项。
  issue 是启动问题的类别；artifacts 是产物文件名（已排序）；artifact_dir 是产物目录的相对路径，仅在收集到产物时给出。

不返回的内容：轨迹里的命令参数、工具输出和推理文本，终端录屏（agent/ 下的 .cast 文件），ACP 事件流，评分日志，以及任何文件的正文。
这两个函数的返回值经 Studio 的批次接口原样送到浏览器，所以只给名字和类别，不给正文。

例外是 transcript()：它读出一份完整轨迹（题目、思考、回复、工具调用和工具的结果），只交给模型（Studio 的 adam_get_trajectory 工具），不进界面的接口。
"""
from tools.records import identifier, read_json
from ...core.traces import read_turns, tool_names


def tools(run_root, trial: str) -> list[str]:
    """一个试次按发生顺序调用过的工具名列表；run_root 是这次运行的目录，trial 是试次目录名。

    例：RRSI 试次 nginx-request-logging__RfVwKta 返回 35 个 'bash_command'；Codex ACP 试次 overfull-hbox__bTM79Zj 返回 26 个 'execute'。

    拒绝的情况：trial 不是合法标识（identifier() 抛 ValueError）；轨迹不存在、不是普通文件、经符号链接指向 native/ 之外，
      或超过 64 MiB（抛 ValueError('轨迹不存在或超过在线查看上限')）。
    每个名字截到 64 个字符，最多返回 2000 个。
    """
    root = (run_root / 'native').resolve()
    path = root / identifier(trial) / 'agent/trajectory.json'
    if not path.resolve().is_relative_to(root) or not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError('轨迹不存在或超过在线查看上限')
    return [str(name)[:64] for name in tool_names(path) if name][:2000]


def transcript(run_root, trial: str) -> list[dict]:
    """一个试次的完整轨迹（句子序列）：读 native/<试次>/agent/trajectory.json，读法见 core.traces 的 read_turns。

    和 tools() 不同，句子里有命令参数、工具输出和模型的思考；它是给模型读全轨用的，不进界面的接口。
    拒绝的情况同 tools()。
    """
    root = (run_root / 'native').resolve()
    path = root / identifier(trial) / 'agent/trajectory.json'
    if not path.resolve().is_relative_to(root) or not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError('轨迹不存在或超过在线查看上限')
    return read_turns(path)


def details(run_root, repo_root, trial: str) -> dict:
    """一个试次的启动问题与产物清单；不读取任何文件正文，也不改变成绩。

    run_root 须是解析过的绝对路径（未解析时直接返回 {}），repo_root 是项目根，用来把产物目录写成相对路径。
    返回的字典至多三项：
    - issue：result.json 里有 agent_setup（准备阶段已有记录）而没有 agent_execution（答题从未开始）时给出。
      异常堆栈里出现 tmux_session.py 记为 '终端启动失败'，否则记为 '执行框架启动失败'；
    - artifacts：artifacts/manifest.json 里 status 为 ok、type 为 file 的条目对应的文件名，已排序，不含 manifest.json 自己，也不含符号链接；
    - artifact_dir：artifacts/ 目录的相对路径（以 / 结尾），仅当有产物时给出；目录在项目内时相对项目根，否则相对 run_root。

    例：试次 cobol-modernization__ZXHntT2 返回 {'issue': '终端启动失败', 'artifacts': []}；试次 nginx-request-logging__RfVwKta 返回的 artifacts 是 ['benchmark-site.conf', 'nginx-v2.json', ...]，
      artifact_dir 是 'benchmarks/terminal-bench-2.1/output/task-packages/runs/<run_id>/native/<试次>/artifacts/'。
    """
    root = run_root / 'native' / identifier(trial)
    found = {}
    # 要求 run_root 是不含符号链接的绝对路径：这样 root 的真实路径才等于它自己。
    if root.resolve() != root or not root.is_dir():
        return found
    result = root / 'result.json'
    if not result.is_symlink() and result.is_file() and result.stat().st_size <= 4 * 1024 * 1024:
        native = read_json(result)
        # 准备阶段有记录、执行阶段没有：智能体在准备阶段就失败了，例如 Failed to start tmux session。
        if native.get('trial_name') == trial and native.get('agent_setup') and not native.get('agent_execution'):
            trace = (native.get('exception_info') or {}).get('exception_traceback') or ''
            found['issue'] = '终端启动失败' if 'tmux_session.py' in trace else '执行框架启动失败'
    directory = root / 'artifacts'
    manifest = directory / 'manifest.json'
    if directory.is_symlink() or manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 1024 * 1024:
        return found
    names = []
    for entry in read_json(manifest):
        # 只列成功取回的普通文件；取回失败的条目和目录条目不列。
        if not isinstance(entry, dict) or entry.get('status') != 'ok' or entry.get('type') != 'file':
            continue
        path = root / entry['destination']
        if path.parent == directory and path.name != 'manifest.json' and not path.is_symlink() and path.is_file():
            names.append(path.name)
    found['artifacts'] = sorted(names)
    if names:
        base = repo_root if directory.is_relative_to(repo_root) else run_root
        found['artifact_dir'] = str(directory.relative_to(base)) + '/'
    return found
