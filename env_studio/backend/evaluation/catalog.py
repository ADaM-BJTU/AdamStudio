"""评测目录与题集：分支清单、说明文字、发布的题集和 Studio 保存的自定义题集。

上游是同包的 center.py（可选项、计划、历史）与 worker.py（version、description），
  以及 assistant/agent.py；下游是 platform.project 与 env_interface.core.layout。
不导入 FastAPI，可以在服务之外的子进程里使用。

"评测目录"是一个 {分支编号: 条目} 的字典（catalog()），把评测里所有可选的分支各描述一次。
条目有两个来源：评测在 guides() 里给了说明的分支，条目照抄，kind 是评测自己的分类（如 initial、interaction、combined）；其余分支由 description() 按参数推导，
  kind 固定为 'custom'。
center.options() 把它作为 choices 返回，每一项形如：

    {"task": "cancel-async-tasks", "branch": "cancel-async-tasks-package-v1-queued", "accepted": true,
     "kind": "custom", "summary": "数据模式：生成分支；执行场景：取消并等待清理",
     "changes": [["数据模式", "原题", "生成分支"], ["执行场景", "正常完成", "取消并等待清理"]],
     "goal": "实现异步任务的并发上限、取消传播和清理等待。",
     "deliverable": "按该评测的原生交付要求与评分规则验收。", "title": "异步任务取消", "timeout": 900,
     "version": "44315ed045bda8654022fa98f03c9dfcf0b11ed58df13f0460338dab9be4b5b4",
     "benchmark": "<评测>", "group": "custom"}

"题集"（suite）是分支的一个命名集合，有三种：评测用 suites() 发布的只读题集、Studio 保存的自定义题集（各评测的 output/suites/<suite_id>.json，
  内容是 id、name、benchmark、branches），以及固定 id 为 'current' 的"当前题单"（分支范围由调用方用 branches 指定）。
三种都经 suite_data() 落成同一种带分组的 pairs。
"""
import fcntl
from hashlib import sha256
import json

from env_interface import InterfaceError
from env_interface.core import layout
from tools.records import identifier, new_id, read_json, write_json

from ..platform import project
from ..platform.errors import Conflict, NotFound

# 评测要能被提交运行，适配器必须声明的四项能力。
# 少了任何一项，计划、提交、回读都做不完整，这样的评测只出现在题包列表里，不出现在评测中心（见 runnable）。
RUN = frozenset({'run', 'status', 'branches', 'acceptance'})
#: 「当前题单」：从评测目录里由调用方指定分支范围。
CURRENT = 'current'


def digest(value):
    """value 的规范化 JSON（键排序）的 sha256，用作指纹；version() 和 center 的 selection_key、plan_key 都用它。"""
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def runnable():
    """可以提交运行的评测及其展示名，按登记顺序排列，每项 {"benchmark": ..., "label": ...}。

    "可以提交运行"的判据是适配器声明的 capabilities 包含 RUN 里的四项。
    登记顺序即 env_interface 的注册顺序。
    """
    return [{k: b[k] for k in ("benchmark", "label")}
            for b in project.api.list_benchmarks() if RUN <= set(b["capabilities"])]


def benchmarks():
    """runnable() 里的评测标识列表；center.history() 按它逐个评测扫批次。"""
    return [b["benchmark"] for b in runnable()]


def harnesses():
    """执行框架和用到它们的评测，每项 {"harness", "label", "name", "used_by"}。

    前几项来自登记表（project.harnesses()），按登记顺序，name 是登记的目录名；
    评测的运行声明里出现、但不在登记表里的框架（例如某个评测自己的"原生执行框架"）排在后面，name 为 None。
    used_by 是用到这个框架的评测，按登记顺序，每项 {"benchmark", "label", "models"}：
      只列可以提交运行的评测（runnable()），models 是这个评测在该框架下声明的模型。
    例：登记表里只有"框架甲"一个框架、并且只被样例评测的一个运行声明用到时，这一项是
        {"harness": "frame-v1", "label": "框架甲", "name": "frame", "used_by": [{"benchmark": "sample", "label": "样例", "models": [...]}]}。
    某个评测读不到运行声明（run_profiles() 抛 InterfaceError）时跳过它。
    """
    known = {h["harness"]: {**h, "used_by": []} for h in project.harnesses()}
    for row in runnable():
        try:
            profiles = project.api.run_profiles(row["benchmark"])
        except InterfaceError:
            continue
        for profile in profiles:
            item = known.setdefault(profile.harness, dict(harness=profile.harness, label=profile.label or profile.harness, name=None, used_by=[]))
            item["used_by"].append(dict(benchmark=row["benchmark"], label=row["label"], models=[m.id for m in profile.models]))
    return list(known.values())


def version(row):
    """分支内容的指纹；计划核对之后分支被改动，指纹就会变。

    指纹由分支记录的 task_id、branch_id、created_at、params 算出。
    计划在每道题里记下当时的指纹（case['version']），worker.check_branch() 执行前重算一遍比对。
    """
    return digest([row.get(k) for k in ('task_id', 'branch_id', 'created_at', 'params')])


def description(spec, branch):
    """按参数推导一个分支的说明；评测在 guides() 里给了说明的分支不经过这里。

    spec 是题包的清单（api.describe()），branch 是分支记录。
    changes 的每一项是 [参数的展示名, 原来的值, 现在的值]，值用选项的 label 显示，布尔值显示为"开启/关闭"。
    summary 取与这组参数完全相同的预设的 label；没有这样的预设时列前两项变化；参数与默认值一样时是"原题默认参数"。

    例：分支 cancel-async-tasks-package-v1-queued 的参数是 {"mode": "generated", "goal": "cancel", ...}，返回
    {"kind": "custom", "summary": "数据模式：生成分支；执行场景：取消并等待清理",
     "changes": [["数据模式", "原题", "生成分支"], ["执行场景", "正常完成", "取消并等待清理"]],
     "goal": "实现异步任务的并发上限、取消传播和清理等待。",
     "deliverable": "按该评测的原生交付要求与评分规则验收。", "title": "异步任务取消", "timeout": 900}

    timeout 取题包的 run_defaults.timeout_sec，没有再取 native_run.timeout_sec。
    """
    params = branch['params']
    changes = []
    for d in spec.get('parameters', []):
        key = d['name']
        # 原来的值：清单的 defaults 里没有时，取参数自己的 default。
        before = spec.get('defaults', {}).get(key, d.get('default'))
        after = params.get(key, before)
        if after == before:
            continue
        # 显示时把取值换成选项的展示名；没有展示名的选项显示取值本身。
        labels = {str(o['value']): o.get('label') or str(o['value']) for o in d.get('options') or []}
        def label(value):
            """取值的显示文字：有展示名用展示名，布尔值显示开启或关闭，其余转成字符串。"""
            return labels.get(str(value), {True: '开启', False: '关闭'}[value] if type(value) is bool else str(value))
        changes.append([d.get('label') or key, label(before), label(after)])
    # 有一组预设的参数与这个分支完全相同：摘要直接用预设的展示名。
    preset = next((p.get('label') for p in spec.get('presets', []) if p.get('label') and
                   {**spec.get('defaults', {}), **p['params']} == params), None)
    summary = preset or ('；'.join(f'{k}：{v}' for k, _, v in changes[:2]) if changes else '原题默认参数')
    # 与 resolve_budget 同一规则：声明成整数值浮点的时限按整数秒展示。
    timeout = (spec.get('run_defaults') or {}).get('timeout_sec') or (spec.get('native_run') or {}).get('timeout_sec')
    return dict(kind='custom', summary=summary, changes=changes, goal=spec.get('description') or spec.get('title'),
                deliverable='按该评测的原生交付要求与评分规则验收。',
                title=spec.get('title') or spec['id'],
                timeout=int(timeout) if isinstance(timeout, float) and timeout.is_integer() else timeout)


def catalog(benchmark):
    """评测目录：{分支编号: 条目}，适配器给出说明的条目在前，其余分支按参数生成说明。

    先按 guides() 的顺序放入评测给了说明的分支，再按 list_branches() 的顺序补上其余分支；同一道题的清单只取一次。
    所属题包已不存在的分支跳过。
    每个条目都补上 version（分支内容的指纹）和 benchmark。
    评测不在 runnable() 里时抛 ValueError（400）："此评测尚未接入运行接口"。
    """
    if benchmark not in benchmarks():
        raise ValueError('此评测尚未接入运行接口')
    entries = {guide['branch']: dict(guide) for guide in project.api.guides(benchmark)}
    tasks = {s['task_id'] for s in project.api.list_tasks(benchmark)}
    specs = {}
    for row in project.api.list_branches(benchmark):
        task, branch = row['task_id'], row['branch_id']
        if task not in tasks:
            continue
        if branch not in entries:
            if task not in specs:
                specs[task] = project.api.describe(benchmark, task)
            entries[branch] = dict(task=task, branch=branch, accepted=row.get('accepted') is True,
                                   **description(specs[task], row))
        entries[branch].update(version=version(row), benchmark=benchmark)
    return entries


def selected(entries, ids):
    """把分支清单落成目录条目；每道原题只能选一个对照分支。

    ids 为空、或含有目录里没有的分支（分支已被删除）时抛 ValueError，提示重新打开题集；同一道原题选了两个分支也抛 ValueError：对照以原题为单位，一道原题只能带一个对照分支。
    """
    if not ids or any(i not in entries for i in ids):
        raise ValueError('请选择可用分支，若分支已变动请重新打开题集')
    rows = [entries[i] for i in ids]
    if len({p['task'] for p in rows}) != len(rows):
        raise ValueError('每道原题只能选择一个对照分支')
    return rows


def suites_dir(benchmark):
    """评测保存自定义题集的目录：<项目根>/benchmarks/<评测>/output/suites/。"""
    return layout.suites_dir(project.ROOT, benchmark)


def suite_data(benchmark, suite, entries, branches=None):
    """把题集落成带分组的分支清单：评测发布的题集、当前题单，或 Studio 保存的自定义题集。

    返回 {"id", "benchmark", "name", "published", "adjusted", "pairs"}，pairs 的每一项是目录条目加一个 group。
    三种题集：
    - suite 是评测发布的题集 id：分支与分组取自 suites() 的声明，name 就是 id，published 为 True；
    - suite 是 CURRENT：自己没有清单，分支由调用方经 branches 给出，名称显示为"当前题单"；
    - 其余：读取 output/suites/<suite>.json。
      文件不存在抛 NotFound（404），文件里的 benchmark 不是这个评测抛 ValueError。

    branches 给出时覆盖题集自己的清单，adjusted 记录它与清单是否不同。
    评测没给分组的分支一律归为 'custom'。
    例：一份真实计划里的 suite 是发布题集，8 个 pairs 的 group 是 difference 或 control；"当前题单"的 pairs 全是 custom。
    """
    published = {s['id']: s for s in project.api.suites(benchmark)}
    groups = {}
    if suite in published:
        pairs = published[suite]['pairs']
        data = dict(id=suite, name=suite, branches=[pair['branch'] for pair in pairs])
        groups = {pair['branch']: pair['group'] for pair in pairs}
    elif suite == CURRENT:
        data = dict(id=suite, name='当前题单', branches=[])
    else:
        # identifier() 先挡住带斜杠或其它符号的 id，拼出来的路径不会离开题集目录。
        path = suites_dir(benchmark) / f'{identifier(suite)}.json'
        if not path.is_file():
            raise NotFound('题集不存在，请重新选择')
        data = read_json(path)
        if data['benchmark'] != benchmark:
            raise ValueError('题集与评测不匹配')
    rows = selected(entries, data['branches'] if branches is None else branches)
    return dict(id=data['id'], benchmark=benchmark, name=data['name'], published=suite in published,
                adjusted=branches is not None and branches != data['branches'],
                pairs=[{**r, 'group': groups.get(r['branch'], 'custom')} for r in rows])


def store_suite(body, uid):
    """保存自定义题集（uid 为 None 是新建，否则是更新）；名称在同一个评测里唯一。
    返回 suite_data() 的结果。

    保存前先用 selected() 校验分支清单。
    名称不能为空，不能与评测发布的题集 id、"current"、"当前题单"相同，也不能与本评测其它题集的名称重复，否则抛 Conflict（409）。
    更新时 uid 必须以 'suite-' 开头且文件已存在，否则抛 ValueError：
    不允许借更新去动发布题集或别的 id。
    新建的 id 由 new_id('suite') 生成，形如 suite-<时间戳>-<随机后缀>。

    写入放在 output/suites/.lock 的排他锁里：查重与写文件必须连在一起做，否则两个请求可能同时通过查重。
    """
    name = body.name.strip()
    entries = catalog(body.benchmark)
    selected(entries, body.branches)
    folder = suites_dir(body.benchmark)
    folder.mkdir(parents=True, exist_ok=True)
    published = project.api.suites(body.benchmark)
    reserved = {s['id'] for s in published} | {CURRENT, '当前题单'}
    with (folder / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if uid is not None:
            path = folder / (uid + '.json')
            if not uid.startswith('suite-') or not path.is_file():
                raise ValueError('只能更新当前评测的自定义题集')
        # 同名的其它题集（更新时排除自己）也算重名。
        if not name or name in reserved or any(
                p.stem != uid and read_json(p)['name'] == name for p in folder.glob('*.json')):
            raise Conflict('请输入未使用的题集名称')
        uid = uid or new_id('suite')
        write_json(folder / f'{uid}.json', dict(id=uid, name=name, benchmark=body.benchmark, branches=body.branches))
        return suite_data(body.benchmark, uid, entries)
