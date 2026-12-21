"""adam_* 工具的实现，以及把它们提供给插件的内部接口。

上游是项目根的 .opencode/plugins/studio.ts：Studio 托管的 OpenCode 服务里，模型调用 adam_* 工具时由插件向这里发 POST。
下游是 assistant/agent.py 的 Draft、propose、recent，evaluation 的目录与历史，以及 project.api。

接口是一个只监听回环地址、端口随机的小 HTTP 服务，随 Studio 启动、随 Studio 退出（由 opencode/process.py 调用 serve()）：

    POST /context         {"studio": <草稿>, "session": <会话编号>}
                     → {"ok": true, "text": "<注入系统提示的\\"当前环境\\">"}
    POST /tools/<工具名>   {"studio": <草稿>, "args": {...}, "session": <会话编号>, "turn": <本轮用户消息编号>}
                     → {"ok": true, "result": <给模型的 JSON>, "card": <给界面的卡片，可省略>}
                     → {"ok": false, "error": "<给模型看的原因>"}

地址和凭据由 process.py 放进 OpenCode 服务的环境变量（STUDIO_TOOL_URL、STUDIO_TOOL_TOKEN），
  每个请求都要带 Authorization: Bearer <凭据>，对不上返回 403。
studio 是前端随每条消息发来的草稿（assistant/agent.py 里 DraftRequest 的字段，外加草稿版本 revision）；
  session 和 turn 是 OpenCode 的会话编号和本轮用户消息编号，只用来判断"本轮是否已有待确认的建议"。
助手有两种模式，由 studio 里的 mode 区分：
- 本题模式：studio 带当前题目的草稿，工具都相对这道题工作；
- 总览模式：studio 只有 {"mode": "overview"}（可以带评测中心当前的请求 selection 和草稿版本 revision），没有当前题目。
  "当前环境"注入的是全部评测和执行框架的概览，加上 benchmarks/ 下还没接入的目录；只读工具要用参数里的 benchmark、task_id 指定题目；
  接入和搭建评测也在这个模式下做（从 adam_connect_benchmark 开始）。
  早先另有一种构建模式（mode 是 "build"），已经并入总览：还开着的旧页面发来这个标记时同样按总览处理。
  评测的整个生命周期都不需要题目：查可选项（get_evaluation_options）、准备评测、看历史和进度（list_runs、get_results）、看轨迹（get_trajectory）、停止（stop_evaluation）；
  改草稿、建分支、看用户附加的轨迹必须有当前题目，这时提示模型请用户切到本题模式。

result 是给模型看的 JSON，只留模型需要知道的；card 是给界面看的卡片数据，插件把它放进工具结果的 metadata.studio：

    {"kind": "patch", "patch": {"mode": "generated"}, "before": {...}, "revision": <草稿版本>}
    {"kind": "create" | "evaluate" | "suite" | "connect" | "results" | "stop", ..., "revision": <草稿版本>}

规则与助手一贯的约定相同：工具都不执行任何改动，只留下待用户确认的卡片；
  一轮（同一条用户消息之后）只能有一项待确认的建议；结果超过 LIMIT 个字符时让模型缩小查询范围。
"""
from functools import wraps
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from threading import Thread
from types import SimpleNamespace
import traceback

from pydantic import ValidationError

from env_interface import InterfaceError
from tools import machine_config

from ..assistant.agent import CLIP, CLIP_MAX, Action, Draft, DraftRequest, PlanArguments, ToolError, active, halt, propose, recent, runs, transcript
from ..evaluation import catalog, center
from ..platform import errors, project
from ..workspace.sources import candidates, readiness

# 一次工具调用的结果超过这个字符数就拒绝返回，让模型缩小查询范围。
LIMIT = 64000
# 已经留下一项待确认建议的 (会话编号, 本轮用户消息编号)。
# 新的一轮换一个新的用户消息编号，所以旧条目不会再被查到；表太长时丢掉最早的。
_pending: dict[tuple[str, str], None] = {}
#: 总览模式的标记：studio 里的 mode 是这个值时没有当前题目（见模块说明）。
OVERVIEW = 'overview'
#: 早先的构建模式的标记：那一种模式已经并入总览，只是还开着的旧页面可能继续发它，收到时按总览处理。
FORMER_BUILD = 'build'
#: 必须有当前题目的只读工具：本题模式用当前题目；总览模式下要在参数里同时给出 benchmark 和 task_id。
NEEDS_TASK = {'get_task', 'get_parameters', 'list_branches', 'list_trajectories'}
#: 只在本题模式可用的工具：它们改的是当前题目的草稿。
TASK_ONLY = {'propose_patch', 'create_branch'}
#: 按批次看轨迹的工具：总览模式下给了 batch 就不需要题目，没给才要 benchmark 和 task_id（见 _invoke）。
BY_BATCH = 'get_trajectory'
#: 总览模式下要指定题目时的提示。
NO_TASK = '现在没有选定的题目。请在参数里同时给出 benchmark 和 task_id（可以用 adam_list_tasks 查），或请用户把助手切到"本题"模式。'
#: 总览模式下调用只在本题模式可用的工具时的提示。
NEED_MODE = '这个操作针对当前打开的题目。请用户在编辑器里打开一道题，并把助手切到"本题"模式。'
#: 适配器说"这个评测不提供轨迹"时的原话（env_interface/protocol.py 的基类）；别的话说明是这次试次自己的问题。
UNSUPPORTED = '该评测不提供轨迹'


def _no_task(body):
    """这次调用是不是总览模式：是就返回总览的标记（旧页面发来的构建标记也算总览），本题模式没有 mode，返回 None。"""
    studio = body.get('studio')
    return OVERVIEW if isinstance(studio, dict) and studio.get('mode') in (OVERVIEW, FORMER_BUILD) else None


class _NoTask:
    """总览模式下代替草稿的对象：没有题目，只有评测中心当前的请求（req.selection）。

    为题集准备评测、接入评测、查成绩和能力都用不到题目，propose() 和这几个工具只读它的 req。
    它没有 current（本题模式的草稿才有），propose() 据此拒绝针对当前题目的操作。
    """

    def __init__(self, req):
        self.req = req


def _selection(studio):
    """评测中心当前的请求（前端放在 studio.selection 里），按 center.Evaluation 规范化，去掉 None 和 plan_key、request_id。

    例：selection 是 {"benchmark": "sample", "branches": ["a"]} 时返回它本身（规范化后）；没有 selection 或它不合规范时返回 None。
    """
    value = studio.get('selection')
    if not isinstance(value, dict):
        return None
    try:
        return center.Evaluation.model_validate(value).model_dump(exclude_none=True, exclude={'plan_key', 'request_id'})
    except ValidationError:
        return None


def _public(fn):
    """把校验错误变成适合返回给模型的 ToolError。

    只有两类原因原样交给模型，它们的消息按约定本来就是写给用户看的：
    - ToolError，例如"参数已锁定：mode"；
    - 领域错误（platform/errors.py 的 StudioError 及其子类），例如 propose() 的"此题还没有可用于原题对照的分支"。
    工具参数不合入参（pydantic 的 ValidationError）时报出第一处，例如"repeats: Input should be less than or equal to 3"。
    其余异常（InterfaceError、普通 ValueError、OSError、KeyError、TypeError）一律换成一句笼统的 ToolError：它们的消息可能带着磁盘路径或评测内部的细节。
    """
    @wraps(fn)
    def wrapped(*args, **kwargs):
        """调用原函数，按上面的规则把异常换成 ToolError。"""
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        # 领域错误也是 ValueError 的子类，必须排在下面笼统的那一类之前。
        except errors.StudioError as exc:
            raise ToolError(str(exc)) from None
        except ValidationError as exc:
            error = exc.errors()[0]
            raise ToolError('.'.join(map(str, error['loc'])) + ': ' + error['msg']) from None
        except (InterfaceError, OSError, ValueError, KeyError, TypeError):
            raise ToolError('当前任务数据或参数不可用，请在 Studio 中检查任务和评测配置。') from None
    return wrapped


@_public
def context(body):
    """拼出注入系统提示的"当前环境"：题包的标识、标题和说明，草稿的基线、生效参数、相对基线的变化和可比性，以及锁定项、评测中心的请求、附加的轨迹。

    例：题包 <评测>/cancel-async-tasks 的草稿把 mode 改成 generated、并锁定了 goal 时返回

        - 题包：<评测> / cancel-async-tasks
        - 标题：异步任务取消
        - 说明：实现异步任务的并发上限、取消传播和清理等待。
        - 基线：原题默认值
        - 相对基线的变化：{"mode": {"before": "original", "after": "generated", "layer": "initial_state"}}
        - 评分可比性：{"comparable_to_parent": true, "breaking_dims": [], "grading_compatibility": "A"}
        - 当前生效的参数：{"mode": "generated", ...}
        - 锁定的参数（不能提议修改）：["goal"]
        - 评测中心当前的请求：无
        - 本轮附加的轨迹：无

    题面原文和每个参数的取值说明不在这里：模型需要时调用 adam_get_task、adam_get_parameters。
    总览模式没有草稿，改为注入全部评测和执行框架的概览，以及还没接入的目录（_overview_text）。
    """
    if _no_task(body):
        return {'ok': True, 'text': _overview_text()}
    draft = _draft(body)
    req = draft.req
    selection = json.dumps(req.selection, ensure_ascii=False) if req.selection else '无'
    return {'ok': True, 'text': '\n'.join([
        '## 当前环境（Studio 实时提供）',
        f'- 题包：{req.benchmark} / {req.task_id}',
        f'- 标题：{draft.spec.title}',
        f'- 说明：{draft.spec.description or "无"}',
        f'- 基线：{req.parent_branch_id or "原题默认值"}',
        '- 相对基线的变化：' + (json.dumps(draft.current['changes'], ensure_ascii=False) if draft.current['changes'] else '无'),
        '- 评分可比性：' + json.dumps(draft.current['comparability'], ensure_ascii=False),
        '- 当前生效的参数：' + json.dumps(draft.params, ensure_ascii=False),
        '- 锁定的参数（不能提议修改）：' + (json.dumps(req.locked, ensure_ascii=False) if req.locked else '无'),
        f'- 评测中心当前的请求：{selection}',
        f'- 本轮附加的轨迹：{req.trace_id or "无"}',
    ])}


def _survey():
    """总览模式的数据：每个评测一项的 rows，加上执行框架的清单 frames（catalog.harnesses() 的结果）。

    例：rows 的一项是 {"benchmark": "sample", "label": "样例", "tasks": 3, "runnable": True, "capabilities": [...], "harnesses": ["OpenCode"]}：
      runnable 表示能不能提交评测，harnesses 是用到它的执行框架的展示名。
    """
    frames = catalog.harnesses()
    runnable = {row['benchmark'] for row in catalog.runnable()}
    rows = []
    for b in project.api.list_benchmarks():
        used = list(dict.fromkeys(f['label'] for f in frames for u in f['used_by'] if u['benchmark'] == b['benchmark']))
        rows.append(dict(benchmark=b['benchmark'], label=b['label'], tasks=b['task_count'], runnable=b['benchmark'] in runnable,
                         capabilities=b['capabilities'], harnesses=used))
    return rows, frames


def _overview_text():
    """总览模式注入系统提示的"当前环境"：全部评测（题量、能否提交评测、执行框架）、全部执行框架，以及 benchmarks/ 下还没接入的目录。

    某个评测具体还差什么不在这里展开：模型用 adam_connect_benchmark 带上 benchmark 去查（workspace/sources.py 的 readiness）。
    例：已接入 sample、目录里还有一个没接入的 <目录> 时返回

        ## 当前环境（Studio 实时提供）
        - 模式：总览（没有选定的题目，回答时不针对某一道题）
        - 已接入的评测：1 个
          - sample（样例）：3 道题；可以提交评测；执行框架：<框架>
        - 执行框架：<框架>（<标识>）
        - benchmarks/ 下尚未接入的目录：<目录>
        - 本机设置（configs/machine.toml）：未填 <键> 或 齐全
    """
    rows, frames = _survey()
    lines = ['## 当前环境（Studio 实时提供）', '- 模式：总览（没有选定的题目，回答时不针对某一道题）', f'- 已接入的评测：{len(rows)} 个']
    for b in rows:
        lines.append(f"  - {b['benchmark']}（{b['label']}）：{b['tasks']} 道题；{'可以提交评测' if b['runnable'] else '不能提交评测'}；"
                     f"执行框架：{'、'.join(b['harnesses']) or '无'}")
    lines.append('- 执行框架：' + ('、'.join(f"{f['label']}（{f['harness']}）" for f in frames) or '无'))
    # 接入和搭建评测也在这个模式下做：没接入的目录直接告诉模型，它不必先调工具去找。
    lines.append('- benchmarks/ 下尚未接入的目录：' + ('、'.join(candidates()) or '无'))
    # 地址、代理和网段只在一份本机设置里；缺的项直接告诉模型，评测跑不起来时先看这里。
    unset = machine_config.unset()
    lines.append('- 本机设置（configs/machine.toml）：' + ('未填 ' + '、'.join(key for key, _ in unset) if unset else '齐全'))
    return '\n'.join(lines)


def _draft(body, args=None):
    """按请求里的 studio 建草稿并校验一次参数组合；args 是这次调用的参数，总览模式下从里面取 benchmark 和 task_id。

    本题模式：studio 是 DraftRequest 的字段（可带 revision），直接建当前题目的草稿。
    总览模式：studio 里没有题目。args 里同时给了 benchmark 和 task_id 时，按这道题的默认参数建一份只用来读的草稿；没给全时抛 ToolError（NO_TASK）。
    例：studio 是 {"mode": "overview"}、args 是 {"benchmark": "sample", "task_id": "count"} 时，返回 sample/count 在默认参数下的草稿。
    """
    studio = body.get('studio')
    if not isinstance(studio, dict):
        raise ToolError('请求里没有题包草稿。')
    if _no_task(body):
        target = {k: args[k] for k in ('benchmark', 'task_id') if isinstance(args, dict) and isinstance(args.get(k), str) and args[k]}
        if target.keys() != {'benchmark', 'task_id'}:
            raise ToolError(NO_TASK)
        studio = {**studio, **target, 'params': {}}
    req = DraftRequest.model_validate({k: v for k, v in studio.items() if k in DraftRequest.model_fields})
    return Draft(req)


# 下面每个工具接收 (draft, args)，返回 (给模型的结果, 给界面的卡片或 None)。
# 工具名就是模型看到的 adam_<名字>，清单在文件末尾的 TOOLS。
# 总览模式下 draft 是 _NoTask（没有题目）：需要题目的工具由 _invoke 挡在前面并给出提示。


def get_task(draft, args):
    """读取一道题目、草稿相对基线的变化及评分可比性；args['full'] 为真时附完整公开题面。

    本题模式看当前题目；总览模式下 _invoke 已经按 args 里的 benchmark、task_id 建好草稿。
    """
    if not isinstance(args.get('full', False), bool):
        raise ToolError('full: 应为 true 或 false。')
    req = draft.req
    result = dict(benchmark=req.benchmark, task_id=req.task_id, title=draft.spec.title,
                  description=draft.spec.description, parent_branch=req.parent_branch_id,
                  changes=draft.current['changes'], comparability=draft.current['comparability'])
    if args.get('full'):
        result['instruction'] = project.api.preview(req.benchmark, req.task_id, draft.params)['instruction']
    return result, None


def get_parameters(draft, args):
    """读取一道题目的生效参数、可选值、范围、预设、锁定项和依赖约束（哪个题目见 get_task）。"""
    req = draft.req
    fields = {'name', 'label', 'type', 'options', 'min', 'max', 'effect', 'requires', 'conflicts', 'comparable_to_parent'}
    return dict(params=draft.params, locked=req.locked, constraints=draft.spec.constraints,
                parameters=[p.model_dump(mode='json', include=fields, exclude_none=True) for p in draft.spec.parameters],
                presets=[p.model_dump(mode='json', exclude={'question'}) for p in draft.spec.presets]), None


def list_branches(draft, args):
    """列出一道题目的分支编号、创建时间和修改摘要（最多 20 个；哪个题目见 get_task）。"""
    req = draft.req
    rows = project.api.list_branches(req.benchmark, req.task_id)
    spec = project.api.describe(req.benchmark, req.task_id)
    return dict(total=len(rows), branches=[dict(branch_id=b['branch_id'], created_at=b.get('created_at'),
                      summary=catalog.description(spec, b)['summary']) for b in rows[:20]]), None


def _benchmark(draft, args):
    """工具要看的评测：总览模式下取 args 里的 benchmark，没给就提示；本题模式是当前题目所在的评测。"""
    benchmark = args.get('benchmark') or (None if isinstance(draft, _NoTask) else draft.req.benchmark)
    if not isinstance(benchmark, str) or not benchmark:
        raise ToolError('请用 benchmark 指定要看哪个评测（可以用 adam_list_benchmarks 查），或请用户把助手切到"本题"模式。')
    return benchmark


def _uid(args):
    """args 里的批次编号；没给或不是字符串时抛 ToolError。"""
    uid = args.get('batch')
    if not isinstance(uid, str) or not uid:
        raise ToolError('batch: 应为批次编号（adam_list_runs 或 adam_get_results 的结果里有）。')
    return uid


def _batch(args):
    """按 args 里的 batch 找到批次并读出它（center.batch()）；编号不对时抛 ToolError。"""
    record = next((r for r in center.history() if r['id'] == _uid(args)), None)
    if record is None:
        raise ToolError('没有这个批次，请用 adam_list_runs 核对批次编号。')
    return center.batch(record['benchmark'], record['id'])


def _index(value, name, size):
    """下标参数（get_trajectory 的 case、trial）：不给是 0，给了必须是 0 到 size-1 之间的整数。"""
    if not size:
        raise ToolError(f'{name}: 这里还没有可看的试次。')
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < size:
        raise ToolError(f'{name}: 应为 0 到 {size - 1} 之间的下标（见 adam_get_results 返回的 cases，或其中某一道的 results）。')
    return value


def _page(args, total):
    """分页参数（get_trajectory 的 from、count、clip）：from 是这一页从第几句开始（不给是 0），count 是这一页最多几句（不给就装到一页为止），
    clip 是每段文字最多显示多少字符（不给是 CLIP）。返回三者。
    """
    start = args.get('from')
    if start is None:
        start = 0
    if not isinstance(start, int) or isinstance(start, bool) or not 0 <= start < total:
        raise ToolError(f'from: 应为 0 到 {total - 1} 之间的句子编号（上次结果里的 total 是句子的总数）。')
    count = args.get('count')
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 1000):
        raise ToolError('count: 应为 1 到 1000 之间的整数。')
    clip = args.get('clip')
    if clip is None:
        clip = CLIP
    if not isinstance(clip, int) or isinstance(clip, bool) or not 200 <= clip <= CLIP_MAX:
        raise ToolError(f'clip: 应为 200 到 {CLIP_MAX} 之间的整数。')
    return start, count, clip


def get_results(draft, args):
    """查询一个批次的进度与成绩（agent.summary）；查到的批次交给界面显示运行链接。

    给了 batch 时看这一个批次，不需要题目。
    不给时看最近一个匹配的批次：scope 为 all 时看整个工作区，为 task（本题模式的默认值）时看一道题——本题模式是当前题目，
      总览模式要在 args 里给出 benchmark 和 task_id（这时 all 是默认值）。
    """
    no_task = isinstance(draft, _NoTask)
    if (scope := args.get('scope', 'all' if no_task else 'task')) not in ('task', 'all'):
        raise ToolError('scope: 应为 task 或 all。')
    uid = args.get('batch')
    if uid is not None:
        _uid(args)
    task, benchmark = (args.get('task_id'), args.get('benchmark')) if no_task else (draft.req.task_id, draft.req.benchmark)
    if uid is None and scope == 'task' and not (isinstance(task, str) and task and isinstance(benchmark, str) and benchmark):
        raise ToolError(NO_TASK)
    record = recent(uid=uid) if uid is not None else (recent(task, benchmark) if scope == 'task' else recent())
    if not record:
        return {'message': '没有这个批次，请用 adam_list_runs 核对批次编号。' if uid is not None else '没有匹配的运行记录'}, None
    return record, dict(kind='results', id=record['id'], benchmark=record['benchmark'])


def get_trajectory(draft, args):
    """查看一次试次的轨迹，三种点名方式：

    - 给了 batch：某个批次里的一道题的一次试次（case 是题目在 cases 里的下标，trial 是试次在它的 results 里的下标，都从 0 数、不给是 0），
      返回这次试次的完整轨迹（assistant/agent.py 的 transcript 洗成的一页：题目、模型的思考和回复、每次工具调用的参数和结果，每句一行带编号）和这一页的说明，
      不需要题目；轨迹长时按 from 接着读下一页，见 _page；
    - 给了 trace_id：一道题的历史试次（list_trajectories 列出的编号）的摘要和工具调用统计；
    - 本题模式下都不给：用户本轮附加的轨迹，没有附加时提示模型先请用户附加。
    """
    uid = args.get('batch')
    if uid is not None:
        data = _batch(args)
        index = _index(args.get('case'), 'case', len(data['cases']))
        row = data['cases'][index]
        if not row.get('run_id'):
            return {'message': f'这道题（{row["task"]}）还没有开始运行，没有轨迹。'}, None
        number = _index(args.get('trial'), 'trial', len(row['results']))
        result = row['results'][number]
        head = dict(batch=data['id'], benchmark=data['benchmark'], case=index, task=row['task'], kind=row['kind'], branch=row.get('branch'),
                    trial=number, reward=result.get('reward'), passed=result['passed'],
                    steps=result.get('steps'), tool_calls=result.get('tool_calls'))
        try:
            turns = project.api.trial_transcript(data['benchmark'], row['run_id'], result['trial'])
        except ValueError as exc:
            if str(exc) != UNSUPPORTED:
                raise ToolError('这次试次没有留下可读取的轨迹（原生文件已经归档）。') from None
            # 这个评测只提供了工具名：退回只给工具名的结果。
            try:
                return dict(head, tools=project.api.trial_tools(data['benchmark'], row['run_id'], result['trial'])), None
            except ValueError:
                raise ToolError('这次试次没有可读取的轨迹（评测不提供轨迹，或原生文件已经归档）。') from None
        start, count, clip = _page(args, len(turns))
        text, page = transcript(turns, start, count, clip)
        return dict(head, trace=text, **page), None
    trace_id = args.get('trace_id') or (None if isinstance(draft, _NoTask) else draft.req.trace_id)
    if not trace_id:
        return {'message': '请用户先附加当前任务的轨迹。'}, None
    if not isinstance(trace_id, str) or not re.fullmatch(r'[a-f0-9]{24}', trace_id):
        raise ToolError('trace_id: 应为 24 位十六进制的轨迹编号（adam_list_trajectories 的结果里有）。')
    return project.api.trial_summary(draft.req.benchmark, draft.req.task_id, trace_id), None


def list_trajectories(draft, args):
    """列出一道题的历史试次（最新的 20 个）：轨迹编号、时间、分支、得分；哪个题目见 get_task。"""
    req = draft.req
    try:
        rows = project.api.trials(req.benchmark, req.task_id)
    except ValueError:
        raise ToolError('这个评测不提供轨迹。') from None
    return dict(benchmark=req.benchmark, task_id=req.task_id, total=len(rows), trials=rows[:20]), None


def get_capabilities(draft, args):
    """查看一个评测支持的能力、助手可用的工具清单和评测中心当前的请求。

    本题模式看当前题目所在的评测；总览模式下由 args 的 benchmark 指定。
    """
    benchmark = _benchmark(draft, args)
    return dict(benchmark=benchmark, capabilities=list(project.api.adapter(benchmark).capabilities),
                tools=['adam_' + name for name in TOOLS], selection=draft.req.selection), None


def get_evaluation_options(draft, args):
    """查看一个评测可以怎么配置（准备评测前先查它）：题集，以及每个执行框架下可选的模型、对照范围、版本、重复与并发的上限和可调的预算。

    数据取自评测中心的 options()，去掉模型用不到的分支目录。
    current 是评测中心里这一批此刻的选题（用户在题单卡上确认过的调整就在那里）：{"suite", "name", "tasks", "adjusted"}，
      没有选题时是 None；suites 里的"当前题单"自己没有清单、是个空壳，它的 tasks 跟着 current 走。
    本题模式看当前题目所在的评测；总览模式下由 args 的 benchmark 指定。
    例：用户确认过"把某道题加进题单"的卡片之后，评测中心的请求里 suite 是 current、branches 是这道题的分支，这里 current 是
      {"suite": "current", "name": "当前题单", "tasks": 1, "adjusted": True}，suites 里"当前题单"的 tasks 也是 1。
    """
    benchmark = _benchmark(draft, args)
    data = center.options(benchmark)
    profiles = []
    for p in data['profiles']:
        item = dict(harness=p['harness'], label=p['label'], models=[dict(id=m['id'], label=m['label']) for m in p['models']],
                    scopes=list(p['scopes']), repeats_max=p['repeats_max'], concurrency_max=p['concurrency_max'])
        if p.get('versions'):
            # 版本只给 commit 的前 12 位：prepare_evaluation 的 revision 接受前缀，模型不必抄完整的 40 位。
            item['versions'] = dict(baseline=p['versions']['baseline'][:12], items=[dict(commit=v['commit'][:12], label=v['label']) for v in p['versions']['items']])
        # 预算策略以第一个声明了预算的模型为准；limits 形如 {"output_tokens": [256, 50000]}，是闭区间。
        budgets = [m['budget'] for m in p['models'] if m.get('budget')]
        if budgets:
            item['budget'] = dict(defaults=budgets[0]['defaults'], limits=budgets[0]['limits'], efforts=budgets[0]['efforts'])
        profiles.append(item)
    suites = [dict(id=s['id'], name=s['name'], published=s['published'], tasks=len(s['pairs'])) for s in data['suites']]
    # 评测中心里这一批的选题：只在对得上这个评测时才算数，用户可能已经在评测中心切到别的评测。
    selection = draft.req.selection if isinstance(draft.req.selection, dict) and draft.req.selection.get('benchmark') == benchmark else {}
    chosen = [branch for branch in (selection.get('branches') or []) if isinstance(branch, str)]
    held = None
    if chosen:
        # 这一批沿用的是哪套题集：请求里写着；它已经不在可选项里时按"当前题单"算（例：评测发布了题集之后，清单里不再有 current 这一项）。
        suite = next((s for s in data['suites'] if s['id'] == selection.get('suite')), None)
        if suite is None:
            suite = dict(id=catalog.CURRENT, name='当前题单', published=False, pairs=[])
        adjusted = suite['id'] == catalog.CURRENT or {pair['branch'] for pair in suite['pairs']} != set(chosen)
        held = dict(suite=suite['id'], name=suite['name'], tasks=len(chosen), adjusted=adjusted)
        # "当前题单"在 suites 里是空壳：它此刻的题数就是这一批选中的分支数。发布或另存的题集仍报自己的题数。
        # 评测发布了题集之后 suites 里没有 current 这一项，这时只在 current 里报。
        if suite['id'] == catalog.CURRENT and (row := next((s for s in suites if s['id'] == catalog.CURRENT), None)):
            row.update(tasks=len(chosen), adjusted=True)
    return dict(benchmark=benchmark,
                suites=suites,
                current=held,
                profiles=profiles), None


def list_runs(draft, args):
    """列出评测批次的历史（agent.runs），最新的在前，每行带进度和成绩；running 为 true 时只列还没结束的批次。

    本题模式默认看当前题目所在的评测，总览模式默认看全部评测；都可以用 benchmark 限定一个评测。
    """
    running = args.get('running', False)
    if not isinstance(running, bool):
        raise ToolError('running: 应为 true 或 false。')
    limit = args.get('limit', 20)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise ToolError('limit: 应为 1 到 50 之间的整数。')
    benchmark = args.get('benchmark') or (None if isinstance(draft, _NoTask) else draft.req.benchmark)
    if benchmark is not None and (not isinstance(benchmark, str) or not benchmark):
        raise ToolError('benchmark: 应为评测的标识。')
    rows = runs(benchmark, running, limit)
    return (dict(runs=rows) if rows else {'message': '没有匹配的运行记录'}), None


def list_benchmarks(draft, args):
    """列出已接入的评测：标识、展示名、题量、能否提交评测、能力和用到它的执行框架（数据见 _survey）。"""
    rows, _ = _survey()
    return dict(benchmarks=rows), None


def list_harnesses(draft, args):
    """列出执行框架：标识、登记名、展示名，以及每个评测在该框架下声明的模型（catalog.harnesses() 的结果）。"""
    return dict(harnesses=catalog.harnesses()), None


def list_tasks(draft, args):
    """列出题目：评测、题号、标题、说明和参数个数；args 的 benchmark 给出时只列这个评测的题目。"""
    benchmark = args.get('benchmark')
    if benchmark is not None and (not isinstance(benchmark, str) or not benchmark):
        raise ToolError('benchmark: 应为评测的标识。')
    rows = project.api.list_tasks(benchmark)
    return dict(total=len(rows), tasks=[{k: row[k] for k in ('benchmark', 'task_id', 'title', 'description', 'parameter_count') if k in row}
                                        for row in rows]), None


def propose_patch(draft, args):
    """复核一项参数修改，留下一张待确认的参数对比卡；校验后没有实际变化时只返回一句说明。"""
    changes = args.get('changes')
    if not isinstance(changes, dict) or not changes:
        raise ToolError('changes: 要给出要修改的参数和新值，例如 {"mode": "generated"}。')
    patch = draft.validate(changes)
    if not patch:
        return {'message': '校验后没有实际变化。'}, None
    return dict(status='待用户确认', summary=draft.describe(draft.raw, patch)), dict(
        kind='patch', patch=patch, before=draft.params)


def _proposal(draft, action):
    """四个卡片类工具共用的实现：经 agent.propose() 生成卡片。
    卡片带计划时，把题数和对照范围告诉模型。
    """
    message, card = propose(draft, action)
    result = dict(status='待用户确认', kind=card['kind'], message=message)
    if plan := card.get('plan'):
        result.update(total=plan['total'], scope=plan['scope'])
    return result, card


def create_branch(draft, args):
    """只在用户要求把当前草稿保存为新分支时，准备创建确认卡，等用户命名和确认。"""
    return _proposal(draft, Action(kind='create'))


def prepare_evaluation(draft, args):
    """为当前任务或题集准备待确认的评测计划；分支还不存在时 propose() 会改给创建卡并带上后续动作。

    已经有批次在执行时在结果里提醒模型：Studio 同一时刻只执行一个批次，用户确认后要等它结束才能提交。
    """
    result, card = _proposal(draft, Action(kind='evaluate', **args))
    if card.get('kind') == 'evaluate' and (waiting := active()):
        result['notice'] = dict(running=waiting, message='已有批次在执行，用户确认后要等它结束才能提交。')
    return result, card


def edit_suite(draft, args):
    """准备调整评测题单；分支还不存在时 propose() 会改给创建卡并带上后续动作。"""
    return _proposal(draft, Action(kind='suite', **args))


def connect_benchmark(draft, args):
    """不带 benchmark：准备接入项目内的新评测，由用户在确认卡上选择题库（目录里是标准文本题时才能这样接入）。

    带 benchmark（项目里的评测目录名）：报告这个评测接入到哪一步了、还差什么（workspace.sources.readiness），不留卡片。
    接入带专用运行时的评测时靠它自查：写适配器并放进 env_interface/adapters/（放进去就算登记，不用改别的文件）、核对各步是否完成，Studio 加载之后能不能列题、运行声明和凭据是否齐全；加载不了时待办里写明原因。
    待办的最后是评测中心这一段：每道题有没有分支、有没有一套现成的题集，待办清空就是打开评测中心能直接评这个评测。
    待办里还会列出本机设置缺的项（地址、代理、网段，在 configs/machine.toml 里填），评测的运行要用到它们。
    """
    name = args.get('benchmark')
    if name is None:
        return _proposal(draft, Action(kind='connect'))
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name):
        raise ToolError('benchmark: 应为项目里的评测目录名（benchmarks/ 下的那一级）。')
    return readiness(name), None


def stop_evaluation(draft, args):
    """准备"请求停止批次"的确认卡（agent.halt）；批次已经结束或不存在时只返回一句说明。"""
    return halt(_uid(args))


#: 工具名 → 实现。留下待确认建议的工具单独列在 PROPOSALS 里，它们受"一轮只能有一项"的约束。
TOOLS = {
    'get_task': get_task, 'get_parameters': get_parameters, 'list_branches': list_branches, 'list_trajectories': list_trajectories,
    'get_results': get_results, 'list_runs': list_runs, 'get_trajectory': get_trajectory, 'get_evaluation_options': get_evaluation_options,
    'get_capabilities': get_capabilities, 'propose_patch': propose_patch,
    'create_branch': create_branch, 'prepare_evaluation': prepare_evaluation, 'edit_suite': edit_suite, 'stop_evaluation': stop_evaluation,
    'connect_benchmark': connect_benchmark,
    'list_benchmarks': list_benchmarks, 'list_harnesses': list_harnesses, 'list_tasks': list_tasks,
}
PROPOSALS = {'propose_patch', 'create_branch', 'prepare_evaluation', 'edit_suite', 'stop_evaluation', 'connect_benchmark'}
#: 每个工具接受的参数名。多出来的参数名一律拒绝：模型拼错参数时得到明确的提示，而不是被悄悄忽略。
#: 总览模式下指定题目的参数（TARGET）另算：见 _invoke。
ARGUMENTS = {
    'get_task': {'full'}, 'get_parameters': set(), 'list_branches': set(), 'list_trajectories': set(),
    'get_results': {'scope', 'batch'}, 'list_runs': {'benchmark', 'running', 'limit'},
    'get_trajectory': {'batch', 'case', 'trial', 'trace_id', 'from', 'count', 'clip'}, 'get_evaluation_options': set(), 'get_capabilities': set(), 'propose_patch': {'changes'},
    'create_branch': set(), 'stop_evaluation': {'batch'},
    'prepare_evaluation': set(PlanArguments.model_fields), 'edit_suite': set(PlanArguments.model_fields), 'connect_benchmark': {'benchmark'},
    'list_benchmarks': set(), 'list_harnesses': set(), 'list_tasks': {'benchmark'},
}
#: 总览模式下用来指定题目或评测的参数。
TARGET = {'benchmark', 'task_id'}
#: 总览模式下接受 TARGET 的工具：需要题目的只读工具，加上按题目看轨迹的 get_trajectory（给了 batch 时不需要）、看某道题或某个评测的成绩、查可选项、查能力和查历史。
TARGETED = NEEDS_TASK | {'get_results', 'get_capabilities', 'get_trajectory', 'get_evaluation_options', 'list_runs'}


def invoke(name, body):
    """执行一次工具调用（POST /tools/<name> 的全部处理）：建草稿、检查本轮是否已有待确认的建议、调用实现，返回给插件的响应。

    例：body 是 {"studio": {"benchmark": "<评测>", "task_id": "count", "params": {}}, "args": {"changes": {"mode": "generated"}},
                "session": "ses_1", "turn": "msg_1"} 时返回
        {"ok": true, "result": {"status": "待用户确认", "summary": "数据模式：原题 → 生成分支。…"},
         "card": {"kind": "patch", "patch": {"mode": "generated"}, "before": {...}, "revision": 7}}
    草稿里的 revision（前端记下的草稿版本）原样写进卡片，界面据此判断卡片是否已经过期。
    失败一律返回 {"ok": false, "error": <给模型看的原因>}：原因的取舍见 _public。
    """
    try:
        return _public(_invoke)(name, body)
    except ToolError as exc:
        return dict(ok=False, error=str(exc))


def _invoke(name, body):
    """invoke() 的实现：按模式准备草稿、检查本轮是否已有待确认的建议、调用工具、登记新的待确认建议。

    草稿按模式准备：
    - 本题模式：建当前题目的草稿（_draft(body)）；
    - 总览模式：
      - 只在本题模式可用的工具（TASK_ONLY）直接拒绝，提示请用户切换模式；
      - 需要题目的只读工具（NEEDS_TASK）按 args 里的 benchmark、task_id 建一份只用来读的草稿；
          get_trajectory 没给 batch 时也一样（按题目的历史试次看轨迹），给了 batch 就不需要题目；
      - 其余工具不建草稿，交给它们一个只带评测中心当前请求的 _NoTask。
    总览模式下 benchmark、task_id 只对接受它们的工具（TARGETED）有效，别的工具带了这两个参数按"没有这个参数"处理；
    本题模式下题目固定是当前题目，任何工具都不接受这两个参数。
    """
    if not isinstance(body, dict):
        raise ToolError('请求体应是一个 JSON 对象。')
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f'没有这个工具：{name}')
    turn = (body.get('session') or '', body.get('turn') or '')
    if name in PROPOSALS and turn in _pending:
        raise ToolError('本轮已有一项待确认的建议，请先让用户确认。')
    args = body.get('args') or {}
    if not isinstance(args, dict):
        raise ToolError('args 应是一个 JSON 对象。')
    no_task = _no_task(body) is not None
    if extra := args.keys() - ARGUMENTS[name] - (TARGET if no_task and name in TARGETED else set()):
        raise ToolError(f'{sorted(extra)[0]}: 没有这个参数。')
    if no_task and name in TASK_ONLY:
        raise ToolError(NEED_MODE)
    if name in NEEDS_TASK or not no_task or (name == BY_BATCH and 'batch' not in args):
        draft = _draft(body, args if no_task else None)
    else:
        draft = _NoTask(SimpleNamespace(benchmark=None, task_id=None, parent_branch_id=None, selection=_selection(body['studio'])))
    result, card = tool(draft, args)
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    if len(text) > LIMIT:
        raise ToolError('结果过长，请缩小查询范围。')
    if card is not None and name in PROPOSALS:
        _pending[turn] = None
        if len(_pending) > 512:
            del _pending[next(iter(_pending))]
    return dict(ok=True, result=result, **({'card': dict(card, revision=body['studio'].get('revision'))} if card is not None else {}))


def serve(token):
    """启动内部接口：只监听回环地址、端口随机，在守护线程里服务；返回这个服务对象（server_address 里是端口，shutdown() 用来停掉它）。

    每个请求都要带 Authorization: Bearer <token>，用恒定时间比较，对不上返回 403。
    单次处理里没预料到的异常记下堆栈后回一句笼统的失败，不让服务线程退出。
    请求和响应都不写访问日志。
    """
    expected = f'Bearer {token}'.encode()

    def reply(handler, status, payload):
        """写出一个 JSON 响应。"""
        data = json.dumps(payload, ensure_ascii=False).encode()
        handler.send_response(status)
        handler.send_header('Content-Type', 'application/json; charset=utf-8')
        handler.send_header('Content-Length', str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    class Handler(BaseHTTPRequestHandler):
        """只接受 POST /context 和 POST /tools/<工具名>。"""

        def do_POST(self):
            """校验凭据、读请求体、分发，最后统一回 JSON。"""
            if not hmac.compare_digest(self.headers.get('Authorization', '').encode(), expected):
                return reply(self, 403, dict(ok=False, error='凭据不匹配'))
            try:
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            except ValueError:
                return reply(self, 400, dict(ok=False, error='请求体不是合法的 JSON'))
            if self.path == '/context':
                work = lambda: context(body)
            elif self.path.startswith('/tools/'):
                work = lambda: invoke(self.path.removeprefix('/tools/'), body)
            else:
                return reply(self, 404, dict(ok=False, error='没有这个接口'))
            try:
                payload = work()
            except ToolError as exc:
                payload = dict(ok=False, error=str(exc))
            except Exception:
                traceback.print_exc()
                payload = dict(ok=False, error='Studio 工具暂时不可用。')
            reply(self, 200, payload)

        def log_message(self, *args):
            """不写访问日志。"""

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    Thread(target=server.serve_forever, name='studio-tools', daemon=True).start()
    return server
