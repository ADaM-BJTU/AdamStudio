"""Terminal-Bench 发布的只读题集（RSI-TB21-v1）和分支指南：说明每个分支考什么、相对原题改了什么。

上游是 adapter 的 suites() 与 guides()，Studio 据此列出可评测的分支并显示说明文字。
只读题包目录（<项目根>/benchmarks/terminal-bench-2.1/task-packages/）下的三个文件和各分支目录里的记录：

    RSI-TB21-v1.json              发布的题集：{"id": "RSI-TB21-v1", "benchmark": "terminal-bench-2.1",
                                    "pairs": [{"task": ..., "branch": ..., "group": "difference"}, ...]}
    hard-suite-v2.1.zh.json       每道题的指南，按题目 ID 和分支类型（initial、interaction、combined）组织
    hard-suite-v2.1-active.json   {"active_branches": [...]}，题集之外仍在维护的分支
    branches/<branch_id>/          branch.json 的 params.suite_v21 是分支类型；acceptance.json 记录是否验收通过

指南里一题的条目（hard-suite-v2.1.zh.json）长这样：

    {"title": "配置网站日志与访问限流", "goal": "...", "deliverable": "...",
     "initial": {"summary": "接口和静态页面分别限流", "changes": [["限流对象", "按来源地址限制网站请求。", "..."]]},
     "interaction": {...}, "combined": {...}}

changes 的每一项是 [改动点, 原题的要求, 分支的要求]。
"""
from tools.records import identifier, read_json
from . import budgets

# PACK 是题包目录，三个只读文件都在它下面；DEFAULT 是评测发布的题集文件的主文件名。
PACK = budgets.BENCH / 'task-packages'
DEFAULT = 'RSI-TB21-v1'


def suites():
    """评测发布的只读题集：读取 RSI-TB21-v1.json，放在列表里返回。

    pairs 的每一项是一道题配一个分支：task、branch，以及 group（'difference' 是能力差异，'control' 是稳定性对照，Studio 按它显示分组）。
    """
    return [read_json(PACK / f'{DEFAULT}.json')]


def explain(guide, kind):
    """从一题的指南里取出某种分支类型的说明：title、goal、deliverable，加上该类型的 summary 和 changes。

    guide 是 hard-suite-v2.1.zh.json 里一题的条目，kind 是 'initial'、'interaction' 或 'combined'。
    条目没有 kind 对应的内容、而 kind 是 'combined' 时，把 initial 与 interaction 两项的 summary 用"；"连接、changes 首尾相接拼出来。
    返回 {'title', 'goal', 'deliverable', 'summary', 'changes'}。
    """
    # 指南里没有 combined 条目时，用 initial 与 interaction 两项拼出综合分支的说明。
    change = guide.get(kind)
    if change is None and kind == 'combined':
        initial, update = guide['initial'], guide['interaction']
        change = {'summary': initial['summary'] + '；' + update['summary'],
                  'changes': initial['changes'] + update['changes']}
    return {**{k: guide[k] for k in ('title', 'goal', 'deliverable')}, **change}


def catalog(branches):
    """返回 {分支 ID: 说明条目}，顺序是题集 RSI-TB21-v1 的 pairs 在前、活跃分支在后，重复的只留第一次。

    branches 是分支目录（正式分支或冻结副本）。
    每个条目的字段是 task、branch、kind（取自 branch.json 的 params.suite_v21）、explain() 给出的 title、goal、deliverable、summary、changes，
      以及 timeout（原题的答题时限，取自 task.toml 的 agent 段）和 accepted（分支目录里有 passed 为 True 的 acceptance.json）。
    例：catalog(<正式分支目录>) 共 60 项，'nginx-request-logging-hard-suite-v2.1-interaction' 一项是
    {'task': 'nginx-request-logging', 'branch': '...', 'kind': 'interaction', 'title': '配置网站日志与访问限流',
     'summary': '提交后新增接口限流，超限返回 429', 'changes': [['策略生效时间', '按起始要求配置并验证一次。', '...']],
     'timeout': 900, 'accepted': True, ...}。
    目录名与 branch.json 里的 branch_id 不一致时抛 ValueError('分支目录与记录不一致')。
    """
    guides = read_json(PACK / 'hard-suite-v2.1.zh.json')
    active = read_json(PACK / 'hard-suite-v2.1-active.json')['active_branches']
    pinned = [pair['branch'] for pair in read_json(PACK / f'{DEFAULT}.json')['pairs']]
    result = {}
    # dict.fromkeys 去重并保持顺序：既在题集里又是活跃分支的，按题集里的位置出现一次。
    for name in dict.fromkeys(pinned + active):
        root = branches / identifier(name)
        if not (root / 'branch.json').is_file():
            continue
        branch = read_json(root / 'branch.json')
        task = identifier(branch['task_id'])
        if branch['branch_id'] != name:
            raise ValueError('分支目录与记录不一致')
        acceptance = root / 'acceptance.json'
        kind = branch['params']['suite_v21']
        result[name] = dict(task=task, branch=name, kind=kind, **explain(guides[task], kind),
                            timeout=int(budgets.native_run(task)['timeout_sec']),
                            accepted=acceptance.is_file() and read_json(acceptance).get('passed') is True)
    return result
