"""评测中心后端：把评测请求变成计划、提交批次、回收结果。
一切以适配器的声明为准。

上游是 main.py（挂载 /api/evaluations 下的路由）和 assistant/agent.py（"准备评测""调整题单"两个提议经 plan_for 出计划，
  查询成绩经 history 与 batch）；下游是 evaluation/catalog.py 与 platform（project、errors），
  再经它到 env_interface（layout 定批次与题集的位置，resolve_budget 算生效预算）。
本模块导入 FastAPI；规则是不依赖请求对象的普通函数，批次的子进程 worker.py 只从这里取 batches_dir。

一次评测从前到后四步：
1. plan_for(body)：把题集落成题单，build_plan 把框架、模型、范围、预算落成逐题的计划，再算出 plan_key。
   POST /plan 把计划交给用户核对；不调用模型，不写文件。
2. submit(body)：重新算一遍，缺凭据或 plan_key 对不上就拒绝；建批次目录、写 plan.json，启动子进程。
3. worker.py：按计划逐题执行，每道题的状态写进 case-NNN.json。
4. batch() 把 plan.json 和各 case 文件拼成当前状态；history() 把每个批次压成一行。

批次记录在 <项目根>/benchmarks/<评测>/output/batches/<batch_id>/，目录内容见 evaluation/__init__.py。
计划（plan_for 的返回）的一个真实例子，对应请求 {"benchmark": "<评测>", "suite": "<发布题集 id>", "harness": "<框架>"}，
  各字段的来历见 build_plan：

    {"suite": {"id": "<题集 id>", "name": "<题集 id>", "published": true, "adjusted": false, "pairs": [8 项]},
     "config": {"harness": "<框架>", "model": "<模型>", "repeats": 1,
                "harness_revision": "be50316e1db05914068a973f322770ef08ed7ba1",
                "output_tokens": 32768, "context_window": 131072, "reasoning_effort": "high"},
     "version": {"commit": "be50316e1db05914068a973f322770ef08ed7ba1", "label": "H0 · Baseline", ...},
     "scope": "both", "concurrency": 1, "cases": [16 项], "total": 16,
     "missing": ["<凭据环境变量名>"], "budget_key": "428e51161fde0a60…", "overrides": {},
     "submit": {"harness": "<框架>", "model": "<模型>", "repeats": 1,
                "harness_revision": "be50316e1db05914068a973f322770ef08ed7ba1"},
     "efforts": ["low", "medium", "high", "xhigh"], "labels": {"harness": "<框架展示名>", "model": "<模型展示名>"},
     "baseline": "be50316e1db05914068a973f322770ef08ed7ba1", "benchmark": "<评测>",
     "benchmark_label": "<评测展示名>", "selection_key": "207cd231111c79e8…", "plan_key": "e88eafffbc54f1d3…"}
"""
import fcntl
from hashlib import sha256
import json
import os
import subprocess
import sys

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from env_interface.core import layout
from env_interface.spec.runs import resolve_budget
from tools.records import identifier, new_id, now, read_json, write_json

from ..platform import project
from ..platform.errors import Conflict, NotFound
from . import catalog

router = APIRouter(prefix='/api/evaluations')
#: Studio 对成本的上限；评测自己声明了更小的上限时以评测为准。
MAX_REPEATS, MAX_CONCURRENCY = 3, 4
# 对照范围的展示名，拼进"某框架只支持…对照"的提示里。
SCOPES = {'original': '仅原题', 'branch': '仅分支', 'both': '原题与分支'}


class Suite(BaseModel):
    """保存题集的请求体：评测标识、名称（1～48 字）、分支编号列表（至少 1 个，不设上限：能选多少由评测目录里有多少分支决定）。

    strict=True，类型不符直接 422。
    """
    model_config = ConfigDict(extra='forbid', strict=True)
    benchmark: str
    name: str = Field(min_length=1, max_length=48)
    branches: list[str] = Field(min_length=1)


class Overrides(BaseModel):
    """手动指定的预算，每一项都可以留空；留空的项不覆盖，由 resolve_budget 按题目包和声明取值。

    例：{"output_tokens": 16384} 只把输出上限改成 16384，时限、上下文窗口、推理强度仍是各题的默认值。
    """
    model_config = ConfigDict(extra='forbid', strict=True)
    timeout_sec: int | None = None
    output_tokens: int | None = None
    context_window: int | None = None
    reasoning_effort: str | None = None


class Evaluation(BaseModel):
    """一次评测请求，也是 POST /plan 与 POST /batches 的请求体。
    留空的字段由评测的声明补齐。

    - benchmark：评测标识，必填。
    - branches：题单的分支编号（至少 1 个，不设上限：一道题选一个分支，能选多少由评测目录决定）。
      给了就覆盖题集自己的清单；与清单不同时，计划里的 adjusted 为 true。
    - suite：题集 id。
      留空取评测发布的第一个题集；评测没有发布题集时取 catalog.CURRENT（"当前题单"），这时要给 branches。
    - harness、model：执行框架与模型的标识。
      留空取 run_profiles() 的第一项，模型取该项的第一个模型。
    - scope：original、branch 或 both。
      留空取声明里最宽的 both；声明不含 both 时取 branch。
    - revision：框架版本，可写 commit 的前缀。
      留空取声明的基线版本。
    - repeats：每道题重复几次，默认 1；concurrency：并发槽位数，默认 1。
      上限见 limits()。
    - overrides：手动指定的预算，见 Overrides。
    - plan_key：用户核对计划时拿到的 plan_key。
      带上它，题单或配置变了就会被拒绝。
    - request_id：前端的请求编号（8～64 位字母、数字、短横线）。
      编号相同的重复提交只生成一个批次。

    只填 benchmark 的请求 {"benchmark": "<评测>"}，得到的是该评测声明的第一个框架、第一个模型、最宽的对照范围和第一个题集。
    extra='forbid'、strict=True：多传字段或类型不符（例如把 repeats 写成字符串）直接 422。
    """

    model_config = ConfigDict(extra='forbid', strict=True)
    benchmark: str
    branches: list[str] | None = Field(default=None, min_length=1)
    plan_key: str | None = None
    request_id: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9-]{8,64}$')
    suite: str | None = None
    overrides: Overrides = Field(default_factory=Overrides)
    harness: str | None = None
    revision: str | None = None
    model: str | None = None
    scope: str | None = None
    repeats: int = Field(default=1, ge=1, le=MAX_REPEATS)
    concurrency: int = Field(default=1, ge=1, le=MAX_CONCURRENCY)


def profile_for(benchmark, harness):
    """按标识取评测声明的执行框架（RunProfile）；留空取第一项。

    标识不在 run_profiles() 的声明里时抛 ValueError（400），消息里列出可选的框架展示名。
    """
    profiles = project.api.run_profiles(benchmark)
    if harness is None:
        return profiles[0]
    for item in profiles:
        if item.harness == harness:
            return item
    raise ValueError(f'该评测不支持执行框架 {harness}，可选：' + '、'.join(p.label for p in profiles))


def default_suite(benchmark):
    """请求没选题集时用的题集 id：评测发布的第一个题集；评测没有发布题集时是 catalog.CURRENT（"当前题单"）。"""
    published = project.api.suites(benchmark)
    return published[0]['id'] if published else catalog.CURRENT


def cases(pairs, scope):
    """每个选中的分支按对照范围展开成待执行的题；原题分支的编号由评测在准备运行时决定。

    scope 是 'both' 时每个分支出两道（先原题、后分支），'original' 只出原题，'branch' 只出分支。
    原题那一道的 branch 和 version 是 None：对照用的原题分支要到执行时才由适配器物化（见 worker.execute）。
    timeout 取目录条目的时限。

    例：pairs 只有一项——{"task": "cancel-async-tasks", "branch": "cancel-async-tasks-package-v1-queued", "version": "44315ed045bda8654022fa98f03c9dfcf0b11ed58df13f0460338dab9be4b5b4", "timeout": null}—— cases(pairs, 'both') 返回两项，
      第二项是
    {"task": "cancel-async-tasks", "branch": "cancel-async-tasks-package-v1-queued", "kind": "branch",
     "version": "44315ed045bda8654022fa98f03c9dfcf0b11ed58df13f0460338dab9be4b5b4", "timeout": null,
     "status": "pending", "results": [], "events": []}，
    第一项除 kind 是 "original"、branch 和 version 是 null 之外完全相同。
    """
    rows = []
    for pair in pairs:
        for kind in ('original', 'branch'):
            if scope in ('both', kind):
                rows.append(dict(task=pair['task'], branch=None if kind == 'original' else pair['branch'], kind=kind,
                                 version=None if kind == 'original' else pair['version'],
                                 timeout=pair['timeout'], status='pending', results=[], events=[]))
    return rows


def build_plan(body, suite):
    """把评测请求落成逐题的计划；不调用模型，也不写文件。
    返回的字典是 plan.json 的主体。

    以一份真实计划为例：评测发布了一个 8 个分支的题集，请求是 scope='both'、repeats=1、concurrency=1，框架、模型、版本都留空。
    返回的每个字段这样来：

    - suite：原样带入的题集记录（id、name、published、adjusted、带 group 的 pairs），见 catalog.suite_data。
    - config：{"harness": 框架标识, "model": 模型标识, "repeats": 1}，加框架声明的固定参数（参数名由 versions.key 指定，
        这里是 "harness_revision": "be50316e1db05914068a973f322770ef08ed7ba1"），再加各题取值相同的预算项：
      output_tokens 32768、context_window 131072、reasoning_effort "high"。
    - version：所选版本的记录 {"commit": ..., "label": "H0 · Baseline", "tree": ..., "sha256": ...}；
      框架没有声明版本时是 None。
    - scope："both"（留空时取声明里最宽的范围）；concurrency：1。
    - cases：cases() 展开的 16 项——每个分支先一道原题（branch、version 为 None），再一道分支对照。
      每项另有 budget，
      即 resolve_budget 的结果 {"values", "sources", "limits"}。例：cancel-async-tasks 的 timeout_sec 是 900、来源
      "题目包"，output_tokens 32768、来源 "项目配置"；limits.timeout_sec 的上限是 900（对照不得超过题目的原生时限），
      而框架声明里的上限是 7200。
    - total：len(cases) * repeats，这里是 16。
    - missing：required_env() 列出的凭据环境变量名里，服务进程的环境没有设置的。
    - budget_key：各题 values 的 sha256；overrides：用户填了的预算项，全空时是 {}。
    - submit：config 里框架 accepts() 的键，这里是 harness、model、repeats、harness_revision；不含预算项。
    - efforts：模型预算声明允许的推理强度 ["low", "medium", "high", "xhigh"]；模型没有预算声明时是 []。
    - labels：{"harness": 框架展示名, "model": 模型展示名}；baseline：框架声明的基线 commit，没有版本时是 None。

    预算规则：每道原题用 resolve_budget 算一次，取值优先级是 overrides > 题目包 run_defaults > 原题 native_run > 框架声明的默认值。
    任何一题不合法都在消息前加上分支标题后抛 ValueError（400）。
    模型没有预算声明时 budget_key 是 None、cases 没有 budget，这时给了 overrides 就抛 ValueError。
    """
    profile = profile_for(body.benchmark, body.harness)
    model = profile.model(body.model or profile.models[0].id)
    # 对照范围必须是这个框架声明的；留空时取最宽的 both，声明里没有 both 就只能跑分支。
    if body.scope is not None and body.scope not in profile.scopes:
        raise ValueError(profile.label + ' 只支持' + '、'.join(SCOPES[s] for s in profile.scopes) + '对照')
    scope = body.scope or ('both' if 'both' in profile.scopes else 'branch')
    if body.revision and profile.versions is None:
        raise ValueError(profile.label + ' 不接受版本参数')
    # 版本按 commit 前缀匹配声明里唯一的一项；留空取基线版本。
    version = profile.version(body.revision or profile.versions.baseline) if profile.versions else None
    # 上限以框架的声明为准，声明为 None 表示不设限。
    # Studio 自己的上限（MAX_REPEATS、MAX_CONCURRENCY）已在请求模型里挡住更大的值，所以这里只会因为框架声明了更小的上限而拒绝，例如声明 max_repeats 1 时 repeats=2。
    for label, value, limit in (('重复次数', body.repeats, profile.max_repeats), ('并发数', body.concurrency, profile.max_concurrency)):
        if limit is not None and value > limit:
            raise ValueError(f'{profile.label}的{label}最多为 {limit}')
    # 运行配置：框架、模型、重复次数，再加框架声明的固定参数（profile.defaults，例如基线版本、压缩开关）。
    config = dict(harness=profile.harness, model=model.id, repeats=body.repeats, **profile.defaults)
    if version is not None:
        config[profile.versions.key] = version.commit
    # 交给适配器的运行参数：框架声明的固定参数（如版本、压缩开关）也一并带上。
    # 只取框架 accepts() 的键；预算参数不在这里，它们因题而异，执行时由 worker 按题并入。
    submit = {key: config[key] for key in ('harness', 'model', 'repeats', *profile.defaults) if key in profile.accepts}
    overrides = body.overrides.model_dump(exclude_none=True)
    rows = cases(suite['pairs'], scope)
    if model.budget:
        budgets = {}
        # 每道原题算一次生效预算；出错时在消息前加上分支的标题，用户知道是哪道题。
        for pair in suite['pairs']:
            try:
                budgets[pair['task']] = resolve_budget(model.budget, project.api.describe(body.benchmark, pair['task']), overrides)
            except ValueError as exc:
                raise ValueError(f"{pair['title']}：{exc}") from exc
        for row in rows:
            row['budget'] = budgets[row['task']]
        values = {task: item['values'] for task, item in budgets.items()}
        # 比较实际生效的预算，而不是用户是否手动填过默认值。
        budget_key = sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
        # 各题取值相同的预算项（例子里是 output_tokens、context_window、reasoning_effort）同时记进 config；
        # 时限因题而异（例子里是 900、1200、3600 秒），不进 config，只在各题的 budget 里。
        for key, value in rows[0]['budget']['values'].items():
            if all(item[key] == value for item in values.values()):
                config[key] = value
    else:
        if overrides:
            raise ValueError(profile.label + ' 没有可调整的预算参数')
        budget_key = None
    # 批次记录自带运行身份的展示名和该框架的基线版本，之后翻看历史不需要再反查声明。
    return dict(suite=suite, config=config, version=version.model_dump() if version else None, scope=scope,
                concurrency=body.concurrency, cases=rows, total=len(rows) * body.repeats,
                missing=[name for name in profile.required_env(model.id) if not os.environ.get(name)],
                budget_key=budget_key, overrides=overrides, submit=submit,
                efforts=list(model.budget.efforts) if model.budget else [],
                labels=dict(harness=profile.label, model=model.label),
                baseline=profile.versions.baseline if profile.versions else None)


def plan_for(body):
    """生成可核对、可复现的计划；提交时带上 plan_key，题单或配置变了就会被拒绝。

    题单由 catalog 决定：body.suite 或 default_suite() 指定题集，body.branches 可以覆盖它的分支清单。
    在 build_plan() 的结果上再补四个字段：
    - benchmark、benchmark_label：评测标识和适配器的展示名；
    - selection_key：sha256([评测, 排序后的 (分支, 分支版本) 列表])，只看选中了哪些分支的哪个版本；
    - plan_key：sha256([selection_key, budget_key, config, scope, concurrency, version])，与运行相关的设置一变它就变：
      换框架或模型、重复次数、并发数、对照范围、框架版本、改变了生效值的预算覆盖、分支内容被改动，都会得到另一个 plan_key。
    body.plan_key 给了且与这次的不同时抛 ValueError（400）："题单、分支或配置已经变化，请重新检查计划"。

    只填 benchmark 的请求与上面例子里的请求得到同一个 plan_key：留空的字段都取声明的第一项，例子里的请求正好就是这些第一项。
    """
    entries = catalog.catalog(body.benchmark)
    suite = catalog.suite_data(body.benchmark, body.suite or default_suite(body.benchmark), entries, body.branches)
    record = build_plan(body, suite)
    adapter = project.api.adapter(body.benchmark)
    record.update(benchmark=body.benchmark, benchmark_label=adapter.label or body.benchmark)
    record['selection_key'] = catalog.digest([body.benchmark, sorted((p['branch'], p.get('version')) for p in suite['pairs'])])
    record['plan_key'] = catalog.digest([record[k] for k in ('selection_key', 'budget_key', 'config', 'scope', 'concurrency', 'version')])
    if body.plan_key and body.plan_key != record['plan_key']:
        raise ValueError('题单、分支或配置已经变化，请重新检查计划')
    return record


def batches_dir(benchmark):
    """评测的批次目录：<项目根>/benchmarks/<评测>/output/batches/。"""
    return layout.batches_dir(project.ROOT, benchmark)


def batch(benchmark, uid):
    """批次的当前状态：plan.json 加上每道题的最新记录。
    GET /batches/{uid} 和 history() 都用它。

    返回值在计划（plan.json 的内容）上补 state、capabilities，以及执行后才有的字段：
    - state 按磁盘上的标记推算。
      只有 stop 文件：'stopping'；两者都没有：'running'；有 done.json：ok 为真是 'completed'（同时有 stop 文件则是 'cancelled'），
        否则是 'error'；'completed' 但有 case 的状态是 error 时改成 'error'；
    - capabilities：适配器声明的能力；finished：done.json 里的结束时间，只在有 done.json 时出现；
    - cases：凡是已有 case-NNN.json 的，用文件内容替换计划里的那一项（多了 status、results、events、started、run_id、finished、reason 等执行后才有的字段）。

    例：真实的 batch-20261214T114354-46290472 返回 state 'completed'、concurrency 4、8 个 case，每项 status 都是 'completed'，
      events 形如 checking → accepted → queued → running → completed。
    批次目录里没有 plan.json 时抛 NotFound（404）。
    """
    folder = batches_dir(benchmark) / identifier(uid)
    if not (folder / 'plan.json').is_file():
        raise NotFound('批次不存在，请刷新列表')
    data = read_json(folder / 'plan.json')
    done, stopped = folder / 'done.json', (folder / 'stop').exists()
    data['state'] = 'stopping' if stopped else 'running'
    data['capabilities'] = list(project.api.adapter(benchmark).capabilities)
    if done.is_file():
        outcome = read_json(done)
        data['finished'] = outcome['finished']
        data['state'] = ('cancelled' if stopped else 'completed') if outcome['ok'] else 'error'
    # 文件名里的序号就是这道题在 plan['cases'] 里的序号；case 文件由 worker 原子替换，读到的总是完整 JSON。
    for i, case in enumerate(data['cases']):
        file = folder / f'case-{i:03d}.json'
        if file.is_file():
            data['cases'][i] = read_json(file)
    if data['state'] == 'completed' and any(c['status'] == 'error' for c in data['cases']):
        data['state'] = 'error'
    return data


def limits(profile):
    """重复与并发的可选上限：Studio 的成本上限与评测声明的上限取小。
    options() 把结果并进每个框架的可选项里。

    例：一个真实评测的第一个框架声明 max_repeats 20、max_concurrency 4，返回
    {"repeats_max": 3, "concurrency_max": 4}；另一个评测沿用自身作业模板的框架声明 max_repeats 1、
    max_concurrency None，返回 {"repeats_max": 1, "concurrency_max": 4}。声明为 None 表示评测不设限，
    这时只用 Studio 的上限。
    """
    return dict(repeats_max=min(profile.max_repeats, MAX_REPEATS) if profile.max_repeats else MAX_REPEATS,
                concurrency_max=min(profile.max_concurrency, MAX_CONCURRENCY) if profile.max_concurrency else MAX_CONCURRENCY)


@router.get('/benchmarks')
def benchmarks():
    """可以提交运行的评测及其展示名（catalog.runnable()），评测中心切换评测的列表。"""
    return catalog.runnable()


@router.get('/options')
def options(benchmark: str):
    """评测中心的可选项：题集、分支目录，以及评测声明的全部执行框架。

    返回 {"benchmark", "benchmarks", "suites", "choices", "profiles"}：
    - suites：评测发布的题集在前；评测没有发布题集时补一个空的"当前题单"；然后是 Studio 保存的自定义题集，新的在前；
    - choices：评测目录（catalog.catalog），每一项的 group 取自 suites[0] 里的分组，不在其中的是 'custom'；
    - profiles：每个执行框架的声明（run_profiles() 的 JSON 形态）加上 limits() 给出的两个上限。
    样例里某评测的 choices 有 441 项：8 项来自评测自己的说明（group 为 difference 或 control），433 项是 'custom'。
    """
    entries = catalog.catalog(benchmark)
    published = project.api.suites(benchmark)
    suites = [catalog.suite_data(benchmark, s['id'], entries) for s in published]
    if not published:
        suites.append(dict(id=catalog.CURRENT, benchmark=benchmark, name='当前题单', published=False, pairs=[]))
    for path in sorted(catalog.suites_dir(benchmark).glob('*.json'), reverse=True):
        try:
            suites.append(catalog.suite_data(benchmark, path.stem, entries))
        except (OSError, ValueError):
            continue  # 引用了已失效分支的自定义题集不出现在可选项里。
    # 分组只对题集里的分支有意义：目录里其余的分支都算 custom。
    published_groups = {p['branch']: p['group'] for p in suites[0]['pairs']}
    for pair in entries.values():
        pair['group'] = published_groups.get(pair['branch'], 'custom')
    return dict(benchmark=benchmark, benchmarks=catalog.runnable(), suites=suites, choices=list(entries.values()),
                profiles=[dict(p.model_dump(mode='json'), **limits(p)) for p in project.api.run_profiles(benchmark)])


@router.get('/questions/{branch}')
def question(branch: str, benchmark: str):
    """原题与分支实际发布的公开题面，返回 {"original": ..., "variant": ...}；分支不在评测目录里时抛 NotFound（404）。"""
    if identifier(branch) not in catalog.catalog(benchmark):
        raise NotFound('题目不在当前题集中')
    return project.api.instructions(benchmark, branch)


@router.post('/suites', status_code=201)
def save_suite(body: Suite):
    """新建自定义题集，返回带 pairs 的题集记录（catalog.store_suite）。"""
    return catalog.store_suite(body, None)


@router.post('/suites/{uid}')
def update_suite(uid: str, body: Suite):
    """更新自定义题集，返回更新后的题集记录（catalog.store_suite）。"""
    return catalog.store_suite(body, identifier(uid))


@router.post('/plan')
def plan(body: Evaluation):
    """返回 plan_for() 的计划供用户核对；不调用模型，不写文件。"""
    return plan_for(body)


@router.post('/batches', status_code=202)
def submit(body: Evaluation):
    """核对计划后派发批次，返回 {"id": <批次 id>}（202）；request_id 相同的重复提交只生成一个批次。

    顺序是：
    1. plan_for() 重新算计划：题单、分支或配置与用户核对过的 plan_key 不一致，会在这里被拒绝（400）；
    2. missing 非空就拒绝：服务端缺少框架或模型要求的凭据环境变量，启动了也只会失败；
    3. 非阻塞地拿 cache/env-studio/dispatch.lock 的排他锁，拿不到抛 Conflict（409）：已有批次在执行；
    4. request_id 给了时，在这个评测已有的 plan.json 里找同一个 request_id：找到且 plan_key 相同就返回原批次的 id，plan_key 不同抛 ValueError；找不到才继续；
    5. 生成批次 id，建批次目录（权限 0700），写入带 id 和 created 的 plan.json；
    6. 启动派发者子进程 worker.dispatch，标准输出和错误追加到批次的 worker.log。
    第 6 步启动失败（OSError）时写 done.json（ok 为假）再抛出（经 main.py 变成 500），批次不会永远停在 running。
    """
    record = plan_for(body)
    if record['missing']:
        raise ValueError('服务端缺少模型凭据：' + ', '.join(record['missing']))
    project.CACHE.mkdir(parents=True, exist_ok=True)
    root = batches_dir(body.benchmark)
    root.mkdir(parents=True, exist_ok=True)
    # 所有评测共用这一把锁，所以同一时刻整个 Studio 只有一个批次在执行。
    with (project.CACHE / 'dispatch.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Conflict('已有批次执行中，请待其结束再提交') from None
        if body.request_id:
            # 幂等：同一 request_id 已经生成过批次就返回它的 id，不再启动第二个。
            for previous in root.glob('*/plan.json'):
                saved = read_json(previous)
                if saved.get('request_id') == body.request_id:
                    if saved.get('plan_key') != record.get('plan_key'):
                        raise ValueError('重复请求与原计划不符')
                    return {'id': saved['id']}
            record['request_id'] = body.request_id
        # 批次 id 形如 batch-<时间戳>-<随机后缀>；派发者按 plan.json 里的 concurrency 决定启动几个执行进程。
        uid = new_id('batch')
        folder = root / uid
        folder.mkdir(mode=0o700)
        write_json(folder / 'plan.json', dict(record, id=uid, created=now()))
        # 子进程的 PATH 前置 <项目根>/runtime/bin：评测的执行器要用项目自己的 Docker CLI 等运行时，而不是服务器上碰巧有的。
        env = dict(os.environ)
        env['PATH'] = str(project.ROOT / 'runtime/bin') + os.pathsep + env.get('PATH', '')
        try:
            # pass_fds 让子进程继承锁的文件描述符：本函数返回后服务关闭自己的一端，锁仍被派发者持有，直到它退出才释放，所以执行期间的再次提交一定拿不到锁。
            # start_new_session=True 让批次脱离服务进程的会话。
            with (folder / 'worker.log').open('ab') as log:
                subprocess.Popen([sys.executable, '-B', '-m', 'env_studio.backend.evaluation.worker', body.benchmark, uid],
                                 cwd=project.ROOT, env=env, start_new_session=True, pass_fds=(lock.fileno(),),
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        except OSError:
            write_json(folder / 'done.json', dict(ok=False, finished=now()))
            raise
    return {'id': uid}


@router.get('/batches')
def history():
    """全部批次的列表，按创建时间从新到旧；评测中心的历史列表每一行来自这里。

    每一行对应一个 <评测>/output/batches/<batch_id>/plan.json，
      经 batch() 补上 state 后只保留这些字段：id、suite、version、config、scope、created、total、state、budget_key、selection_key、benchmark、benchmark_label、labels。
    只扫 runnable() 的评测。
    取值用 get：较早的批次记录里没有后来才加的字段（如 selection_key），行里对应的是 null。
    """
    rows = []
    for benchmark in catalog.benchmarks():
        for path in sorted(batches_dir(benchmark).glob('*/plan.json'), reverse=True):
            data = batch(benchmark, path.parent.name)
            rows.append({k: data.get(k) for k in ('id', 'suite', 'version', 'config', 'scope', 'created', 'total', 'state', 'budget_key',
                                                 'selection_key', 'benchmark', 'benchmark_label', 'labels')})
    return sorted(rows, key=lambda row: row['created'], reverse=True)


@router.get('/batches/{uid}')
def detail(benchmark: str, uid: str):
    """批次详情；试次上附加产物清单和启动问题诊断。

    在 batch() 的结果上，
      给已有 run_id 的 case 的每个试次并入 adapter.trial_artifacts() 的返回（一个真实批次里是 artifacts 和 artifact_dir 两个字段）。
    取不到（原生文件已归档或不完整）的试次跳过，不影响已保存的批次。
    """
    data = batch(benchmark, uid)
    adapter = project.api.adapter(benchmark)
    for row in data['cases']:
        if row.get('run_id'):
            for trial in row['results']:
                try:
                    trial.update(adapter.trial_artifacts(row['run_id'], trial['trial']))
                except (OSError, ValueError):
                    continue  # 已归档或不完整的原生文件不能遮住已保存的批次。
    return data


@router.post('/batches/{uid}/stop')
def stop(benchmark: str, uid: str):
    """请求停止批次：批次还在 running 时在它的目录里创建 stop 文件，然后返回最新状态。

    stop 文件只是一个标记：执行子进程在开始每道题之前检查它，已经在跑的题会跑完。
    所以返回的 state 是 'stopping'，等全部结束后变成 'cancelled'（见 worker 与 batch）。
    """
    if batch(benchmark, uid)['state'] == 'running':
        (batches_dir(benchmark) / uid / 'stop').touch()
    return batch(benchmark, uid)


@router.get('/batches/{uid}/trace/{index}/{trial}')
def trace(benchmark: str, uid: str, index: int, trial: int):
    """批次里一个试次调用过的工具名，按调用顺序；返回 {"tools": [工具名, ...]}。

    index 是 case 在 cases 里的序号，trial 是试次在它的 results 里的序号；越界抛 ValueError（400）。
    """
    data = batch(benchmark, uid)
    if not 0 <= index < len(data['cases']):
        raise ValueError('无效任务')
    row = data['cases'][index]
    if not 0 <= trial < len(row['results']):
        raise ValueError('无效试次')
    return {'tools': project.api.trial_tools(benchmark, row['run_id'], row['results'][trial]['trial'])}
