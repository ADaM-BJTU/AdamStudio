"""adam 助手的领域规则：草稿的校验，以及参数修改和操作意图怎样变成待确认的卡片。

对话、流式输出、工具调用都由 Studio 托管的 OpenCode 服务完成（见 opencode/ 包和项目根的 .opencode/）；
  这里只有 Studio 自己的规则，使用者是 opencode/tools.py——模型调用 adam_* 工具时经它走到这里。

- DraftRequest / Draft：助手所在的草稿——哪个题包、哪些参数、相对哪个父分支，以及参数组合的校验；
- Action / PlanArguments / propose()：把一个操作意图变成待确认的卡片；
- recent() / summary() / runs()：评测批次的详情（进度、成绩、每道题的每次试次）和历史列表；
- transcript()：把一次试次的完整轨迹（句子序列）洗成给模型读的一页文字，长的分页；
- halt()：把"停止这个批次"变成待确认的卡片。

助手自己不执行任何改动，只产出"待确认的提议"，用户在 Studio 里确认后由前端去调相应的接口：
- patch：对当前草稿的参数修改，形如 {"mode": "generated"}，始终相对原始草稿计算；
- action：一张卡片，kind 是 create（保存分支）、evaluate（启动评测，带完整的计划和 plan_key）、suite（调整题集）、connect（接入评测，
    带候选目录）、results（查看某个批次的成绩）之一。

下游是 evaluation（catalog 的目录、center 的计划与历史）、workspace（require_package、可接入的评测候选）和 platform（project、errors）。
"""
import json
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tools.records import identifier

from ..evaluation import catalog, center
from ..platform import errors, project
from ..workspace import sources
from ..workspace.packages import require_package

# 参数可以取的 JSON 值的类型。
Value = str | int | float | bool


class PlanArguments(BaseModel, extra='forbid', strict=True):
    """评测类工具（adam_prepare_evaluation、adam_edit_suite）的参数，字段与评测中心的请求模型 center.Evaluation 对应。

    多一个 target（task 是当前打开的这道题，suite 是题集）、tasks（用户点名的题号，不是分支编号）、suite（点名的题集）和 overrides（手动指定的预算）。
    省略的项由 center.plan_for() 按评测的声明补默认值；可以选哪些见 opencode/tools.py 的 get_evaluation_options。
    description 说明了取值的含义；模型看到的参数说明写在 .opencode/plugins/studio.ts 的工具定义里（Plan），两处保持一致。
    """
    benchmark: str | None = Field(None, description='评测标识；本题模式省略，就是当前题目所在的评测；总览模式必须给出')
    target: Literal['task', 'suite'] | None = Field(None, description='task 是当前打开的这道题，只在本题模式下可用；suite 是题集；省略时本题模式按 task，总览模式按 suite')
    scope: Literal['original', 'branch', 'both'] | None = Field(None, description='原题、分支或两者对照；省略时本题模式评当前草稿的分支，题集沿用评测中心的请求，再不然按评测的声明')
    model: str | None = Field(None, description='被测模型的标识，省略时用评测声明的第一个模型')
    harness: str | None = Field(None, description='执行框架标识，省略时用评测声明的第一个框架')
    revision: str | None = Field(None, description='框架版本（commit 的前缀即可），省略时用基线版本')
    repeats: int | None = Field(default=None, ge=1, le=center.MAX_REPEATS, description='每道题重复几次，省略时按评测的声明')
    concurrency: int | None = Field(default=None, ge=1, le=center.MAX_CONCURRENCY, description='同时跑几道题，省略时按评测的声明')
    tasks: list[str] | None = Field(None, min_length=1, description='点名的题号列表，不是分支编号；只在按题集评测（target 为 suite）时用，不设上限，写了评测里没有的题号会被拒')
    suite: str | None = Field(None, description='题集 id；省略时沿用评测中心的请求，再不然取评测发布的第一个题集')
    overrides: center.Overrides | None = Field(None, description='手动指定的预算（时限、输出上限、上下文窗口、推理强度），留空的项由声明取值')


class Action(PlanArguments):
    """模型提出的一个操作意图：kind 是 create、evaluate、suite、connect 之一，其余字段同 PlanArguments。"""
    kind: Literal['create', 'evaluate', 'suite', 'connect']


class DraftRequest(BaseModel):
    """助手所在的草稿：哪个题包、哪些参数、相对哪个父分支，以及界面上的约束。

    locked 是用户在编辑器里锁定的参数名，提议不能改它们；selection 是评测中心当前的请求（center.Evaluation 的字段）；
    trace_id 是用户本轮附加的试次轨迹编号（24 位十六进制）；
    前端把它连同草稿版本 revision 放在每条消息的 metadata.studio 里，由项目根 .opencode/plugins/studio.ts 的插件转交给 opencode/tools.py。
    extra="forbid"、strict=True：多传字段或类型不符直接 422，allow_inf_nan=False：参数值不能是 NaN 或 Infinity。
    """
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    benchmark: str
    task_id: str
    params: dict[str, Value]
    parent_branch_id: str | None = None
    locked: list[str] = Field(default_factory=list)
    selection: dict | None = None
    trace_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{24}$')


class ToolError(ValueError):
    """适合返回给模型的校验信息。

    Draft.check_keys() 在参数不可编辑或已锁定时抛它；opencode/tools.py 的 _public 把其它异常也换成 ToolError。
    它是 ValueError 的子类。
    """


class Draft:
    """当前草稿及其校验规则；提议都相对它计算。

    几个名字：raw 是"原题默认值加上用户在编辑器里填的参数"，
      还没有经过组合；params 是把 raw 交给 compose() 之后实际生效的参数（模式切换这类规则可能重置别的字段）；current 是 compose() 的完整结果（params、layers、changes、comparability），
      其中的 changes 相对 parent_branch_id 或原题默认值。
    """

    def __init__(self, req: DraftRequest):
        """建草稿，并在构造时校验一次参数组合。

        参数不合法时接口抛 ValueError（400）；locked 或 params 里有题包没有的参数也抛 ValueError（"当前任务包没有这些参数：…"）。
        selection 先按 center.Evaluation 规范化（去掉 None、plan_key、request_id），之后 propose() 直接用它。
        """
        if req.selection is not None:
            req.selection = center.Evaluation.model_validate(req.selection).model_dump(
                exclude_none=True, exclude={'plan_key', 'request_id'})
        self.req = req
        require_package(req.benchmark, req.task_id)
        if req.parent_branch_id is not None:
            identifier(req.parent_branch_id)
        self.spec = project.api.spec(req.benchmark, req.task_id)
        self.dims = self.spec.dimension_map
        self.locked = set(req.locked)
        unknown = (self.locked | req.params.keys()) - self.dims.keys()
        if unknown:
            raise errors.Invalid("当前任务包没有这些参数：" + "、".join(sorted(unknown)))
        self.raw = {**self.spec.defaults, **req.params}
        self.current = self.compose(self.raw)
        self.params = self.current["params"]
        # 组合规则可能改写用户没有填的字段（例如切换模式时重置别的参数）；这些被动改动里碰到锁定项，同样拒绝。
        self.check_keys(self.diff(self.raw, self.params))

    def compose(self, params):
        """在接口的 compose() 之前先做两项本地检查，再返回 compose() 的结果。

        非有限数值（NaN、Infinity）被拒绝；有选项的参数，值"是不是布尔"必须与它的默认值一致，否则抛 ValueError。
        """
        # select 的 Python 等值比较会把 true 当成 1；数值和布尔选项必须分开。
        for key, value in params.items():
            dim = self.dims[key]
            if isinstance(value, float) and not math.isfinite(value):
                raise errors.Invalid(f"{key} 需要有限数值")
            if dim.options and isinstance(value, bool) != isinstance(dim.default, bool):
                raise errors.Invalid(f"{key} 的取值类型不正确")
        return project.api.compose(self.req.benchmark, self.req.task_id, selection=params,
                                   parent_branch_id=self.req.parent_branch_id)

    @staticmethod
    def diff(before, after):
        """after 里新增的、或与 before 不同的键：after 相对 before 的改动。"""
        return {k: v for k, v in after.items() if k not in before or v != before[k]}

    def check_keys(self, patch):
        """一项提议能不能提：patch 里不能有题包没有的参数，也不能有被锁定的参数，否则抛 ToolError。"""
        if unknown := patch.keys() - self.dims.keys():
            raise ToolError("不可编辑的参数：" + "、".join(sorted(unknown)))
        if locked := self.locked.intersection(patch):
            raise ToolError("参数已锁定：" + "、".join(sorted(locked)))

    def validate(self, patch):
        """复核模型或本地候选提出的参数修改，返回真正生效的修改；不合法时抛 ToolError 或 ValueError。

        patch 是相对当前草稿的改动。
        先 check_keys()；再把改动叠到当前参数上 compose() 一次，取实际结果相对 raw 的差异并再核对一遍。
        例：当前草稿是默认参数（mode 为 original）时 validate({"goal": "cancel"}) 返回 {}，因为原题模式下这个参数不生效；
        validate({"mode": "generated"}) 返回 {"mode": "generated"}。
        """
        self.check_keys(patch)
        if not patch:
            return {}
        after = self.compose({**self.params, **patch})["params"]
        # compose.changes 相对父分支，而建议要相对当前草稿，且模式切换可能重置其它字段。
        actual = self.diff(self.raw, after)
        self.check_keys(actual)
        return actual

    def describe(self, before, patch):
        """把一项参数修改写成给用户看的一两句话，每个参数一行。

        例：before 是默认参数、patch 是 {"mode": "generated"} 时，一行是"数据模式：原题 → 生成分支。
        生成分支"：
        参数的展示名、前后取值（换成选项的展示名），再接一段说明——依次取选项的 description、参数的 effect、选项的展示名里第一个非空的，超过 150 字截断。
        参数与父分支的评分口径不同（comparable_to_parent 为假）时加一句提醒。
        """
        lines = []
        for key, value in patch.items():
            dim = self.dims[key]
            option = next((o for o in dim.options if o.value == value), None)
            effect = (option and option.description) or dim.effect or (option and option.label)
            labels = {o.value: o.label for o in dim.options if o.label}
            line = f"{dim.label or key}：{labels.get(before[key], before[key])} → {labels.get(value, value)}"
            if effect:
                line += "。" + (effect if len(effect) <= 150 else effect[:150] + "…")
            if not dim.comparable_to_parent:
                line += "（评分口径变化，不宜直接比较）"
            lines.append(line)
        return "\n".join(lines)


#: 批次里一道题已经结束的状态；pending、checking、accepted、queued 都算还没结束（状态由 evaluation/worker.py 写入）。
SETTLED = frozenset({'completed', 'error', 'cancelled'})
#: 批次和题目的状态给模型看的说法，随结果一起交给模型。
STATES = dict(running='运行中', stopping='正在停止', completed='已完成', cancelled='已取消', error='出错',
              pending='等待', checking='准备中', accepted='已验收', queued='已提交运行')


def _trial(trial, index):
    """一次试次给模型看的样子：下标、得分、是否通过、步骤数和工具调用数；超时或出错时各带一个说明字段。"""
    row = dict(trial=index, reward=trial.get('reward'), passed=trial['passed'], steps=trial.get('steps'), tool_calls=trial.get('tool_calls'))
    if trial.get('error') == 'AgentTimeoutError':
        row['timeout'] = True
    elif trial.get('error'):
        row['error'] = trial['error']
    return row


def headline(data):
    """一个批次的要点：是哪一批、怎么配的、到哪一步了，不带每道题的明细（runs() 的每一行就是它）。

    data 是 center.batch() 的结果。进度和成绩这样数：
    - cases 是题数，done 是其中已经结束的题数，running 是正在准备或运行的题的题号；
    - results 是已经记录下来的试次数，total 是计划要跑的试次数；
    - passed、scored、timeouts 是有效成绩的试次里通过的数量、有效成绩的试次数、超时的试次数。
    例：真实的 batch-20261214T114354-46290472 的要点是 {'id': 'batch-20261214T114354-46290472', 'state': 'completed', 'state_label': '已完成',
      'total': 16, 'cases': 16, 'done': 16, 'running': [], 'results': 16, 'passed': 6, 'scored': 16, 'timeouts': 2, ...}。
    """
    cases = data['cases']
    trials = [t for c in cases for t in c['results']]
    return dict(id=data['id'], benchmark=data['benchmark'], name=data['suite']['name'], state=data['state'], state_label=STATES.get(data['state'], data['state']),
                created=data['created'], finished=data.get('finished'),
                harness=data['labels']['harness'], model=data['labels']['model'], scope=data['scope'],
                repeats=data['config']['repeats'], concurrency=data['concurrency'], total=data['total'],
                cases=len(cases), done=sum(c['status'] in SETTLED for c in cases),
                running=[c['task'] for c in cases if c['status'] not in SETTLED and c['status'] != 'pending'],
                results=len(trials), passed=sum(t['passed'] is True for t in trials), scored=sum(t['passed'] is not None for t in trials),
                timeouts=sum(t.get('error') == 'AgentTimeoutError' for t in trials))


def summary(data):
    """一个批次的详情：headline() 的要点，加上 cases——每道题的下标、题号、是原题还是分支、状态、分支编号和每次试次（_trial）。

    给模型看 get_results 的结果；下标（index、trial）用来在 get_trajectory 里点名要看哪一次试次的轨迹。
    """
    return dict(headline(data), cases=[dict(index=i, task=c['task'], kind=c['kind'], status=c['status'], status_label=STATES.get(c['status'], c['status']),
                                           branch=c.get('branch'), reason=c.get('reason'), results=[_trial(t, n) for n, t in enumerate(c['results'])])
                                      for i, c in enumerate(data['cases'])])


#: 给模型看的一页轨迹最多这么长（字符，按写进 JSON 之后的长度算）。一次工具调用的结果上限是 opencode/tools.py 的 LIMIT（64000），这里留出余量。
PAGE = 52000
#: 每一段文字（一句回复、模型的思考、工具的参数或输出）默认最多显示这么多字符，其余截断并注明省略了多少。
CLIP = 1500
#: clip 最大能调到多少：一句最长是它的两倍多一点（参数和输出各算一段），一句再长也不能超过一页的上限。
CLIP_MAX = 24000


def _line(label, body, omitted):
    """一句轨迹的标记和内容：内容只有一行时跟在标记后面，多行时另起一行并缩进两格；末尾注明省略了多少字。
    例：_line('〔调用 bash〕', 'command=ls -la', 0) 是 '〔调用 bash〕command=ls -la'。
    """
    if not body:
        return label + (f'（共 {omitted} 字，没有显示）' if omitted else '')
    if '\n' not in body:
        return f'{label}{body}' + (f' …（省略 {omitted} 字）' if omitted else '')
    rows = ''.join('  ' + row + '\n' for row in body.rstrip('\n').split('\n'))
    return f'{label}\n{rows}' + ('  …（省略 %d 字）\n' % omitted if omitted else '')


def _readable(text):
    """工具输出是 JSON 时改成缩进排版，读起来不再是一长行；不是 JSON 的原样返回。
    例：'{"a": 1, "b": [1, 2]}' 是 '{\n  "a": 1,\n  "b": [\n    1,\n    2\n  ]\n}'。
    """
    if not text or text[0] not in '{[':
        return text
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except ValueError:
        return text


def _block(turn, is_task, clip):
    """一句轨迹除编号之外的那部分文字：按它是题目、用户的话、思考、回复、工具调用还是工具结果选标记，内容截到 clip 个字符。"""
    def cut(text):
        """(显示的部分, 省略的字符数)。"""
        text = text or ''
        return (text, 0) if len(text) <= clip else (text[:clip], len(text) - clip)
    if turn['role'] == 'user':
        return _line('〔题目〕' if is_task else '〔用户〕', *cut(turn['text']))
    if turn['role'] == 'tool':
        return _line(f"〔结果 {turn['name'] or '工具'}〕", *cut(_readable(turn['text']) or '（没有输出）'))
    if turn['name']:
        # 参数一项一行（只有一个参数时也另起一行，和命令、输出里的换行对齐）：例：command=ls -la、description=列出文件。
        items = turn['arguments'] if isinstance(turn['arguments'], list) else [turn['arguments']]
        return _line(f"〔调用 {turn['name']}〕", *cut('\n'.join(str(item) for item in items if item not in (None, ''))))
    if turn['reasoning']:
        return _line('〔思考〕', *cut(turn['reasoning']))
    return _line('〔回复〕', *cut(turn['text']))


def transcript(turns, start=0, count=None, clip=CLIP):
    """把一次试次的句子序列（适配器的 trial_transcript()）洗成给模型读的一页，返回 (这一页的文字, 这一页的说明)。

    每句占一段：编号（从 0 数，模型用 from 接着读）加类型标记——〔题目〕〔用户〕〔思考〕〔回复〕〔调用 工具名〕〔结果 工具名〕。
    只有一句用户的话时它标成〔题目〕，多轮对话里的都标成〔用户〕；工具输出是 JSON 时改成缩进排版。
    工具的参数写成 key=value，一项一行；一段文字超过 clip 个字符时截断，末尾注明省略了多少字，想看全就用 from 指到这一句、把 clip 调大。
    一页从第 start 句起按顺序装，装到 PAGE 个字符为止（至少装一句），装不下的留给下一页；count 给了时这一页最多这么多个句子。
    例：turns 是 [题目, 思考, 调用 bash, 结果 bash] 时文字是

        0 〔题目〕把 /app 下的日志按日期切分
        1 〔思考〕先看看目录里有什么
        2 〔调用 bash〕
          command=ls -la
          description=列出文件
        3 〔结果 bash〕
          total 12
          …（省略 240 字）

    说明是 {'start': 0, 'end': 4, 'total': 4, 'next': None}；装不下时 next 是下一页的 from。
    """
    # 只有一句用户的话时它就是题目；多轮对话（例：用户模拟器）里每一句都只是用户说的话。
    users = [n for n, turn in enumerate(turns) if turn['role'] == 'user']
    task = users[0] if len(users) == 1 else None
    blocks, end, size = [], start, 0
    for index in range(start, len(turns)):
        if count is not None and index - start >= count:
            break
        # 编号写在每句的前面；每句以换行结尾，多行的一段自己带着换行。
        block = f'{index} ' + _block(turns[index], index == task, clip)
        if not block.endswith('\n'):
            block += '\n'
        length = len(json.dumps(block, ensure_ascii=False))
        if blocks and size + length > PAGE:
            break
        blocks.append(block)
        size += length
        end = index + 1
    return ''.join(blocks), dict(start=start, end=end, total=len(turns), next=end if end < len(turns) else None)


def recent(task=None, benchmark=None, uid=None):
    """最近一个匹配的批次的详情（summary() 的结果）；没有则返回 None。

    给了 uid 时找这一个批次，找不到就是 None。
    不给 uid 时按顺序找最新的一个：给了 task 只看题单里含这道题的批次，给了 benchmark 只看这个评测的批次，都不给就是全部批次里最新的一个。
    """
    for record in center.history():
        if uid is not None:
            if record['id'] != uid:
                continue
        else:
            if benchmark and record['benchmark'] != benchmark:
                continue
            if task and not any(p['task'] == task for p in record['suite']['pairs']):
                continue
        # history 按时间从新到旧，所以第一个匹配的就是最近的批次。
        return summary(center.batch(record['benchmark'], record['id']))
    return None


def runs(benchmark=None, running=False, limit=20):
    """批次的历史，最新的在前，最多 limit 行，每行是 headline()；running 为真时只列还没结束的批次。"""
    rows = []
    for record in center.history():
        if benchmark and record['benchmark'] != benchmark:
            continue
        if running and record['state'] not in ('running', 'stopping'):
            continue
        if len(rows) == limit:
            break
        rows.append(headline(center.batch(record['benchmark'], record['id'])))
    return rows


def active():
    """还没结束的批次（state 是 running 或 stopping）的编号；Studio 同一时刻只执行一个批次，所以通常是最多一个。"""
    return [record['id'] for record in center.history() if record['state'] in ('running', 'stopping')]


def halt(uid):
    """把"停止这个批次"变成待确认的卡片，返回 (给模型的结果, 卡片)。

    卡片是 {"kind": "stop", "id": <批次编号>, "benchmark": <评测标识>}，用户确认后由前端调 POST /api/evaluations/batches/<id>/stop。
    批次不存在，或者已经不在运行时，不留卡片，只返回一句说明。
    例：batch-… 还在 running 时返回 ({'status': '待用户确认', 'batch': 'batch-…', 'state': 'running', ...}, {'kind': 'stop', ...})；
      它已经 completed 时返回 ({'message': '这个批次已经结束（已完成），不需要停止。'}, None)。
    """
    for record in center.history():
        if record['id'] != uid:
            continue
        if record['state'] not in ('running', 'stopping'):
            return {'message': f"这个批次已经结束（{STATES.get(record['state'], record['state'])}），不需要停止。"}, None
        return dict(status='待用户确认', batch=uid, benchmark=record['benchmark'], state=record['state'], total=record['total']), dict(
            kind='stop', id=uid, benchmark=record['benchmark'])
    return {'message': '没有这个批次，请用 adam_list_runs 核对批次编号。'}, None


def propose(draft, action):
    """把一个操作意图变成待确认的卡片；这里不写任何东西，也不调用评测模型。
    返回 (给用户的一句话, 卡片)。

    卡片按 kind：
    - connect：{"kind": "connect", "sources": [可接入的评测目录名]}，用户在卡片上选择题库；
    - create：{"kind": "create"}，用户命名并确认后由前端调 POST /api/branches；
    - evaluate、suite：把请求落成 center.Evaluation，经 center.plan_for() 算出完整计划。
      卡片是
      {"kind": ..., "config": 补齐后的请求（含 plan_key）, "plan": 计划}。evaluate 卡片确认后，前端带着 config 提交
      批次；suite 卡片确认后，前端带着 config 打开评测中心的题单调整。计划在这一步就算好，确认时看到的就是将要
      提交的内容，提交时 plan_key 对不上会被拒绝。

    几条前置判断，报错的原因都是写给模型看的，照着改参数就能过：
    - target 为 task 时评的就是当前打开的这道题：总览模式下没有当前题目，或者 action.benchmark 不是当前草稿的评测，都抛 Invalid，提示去掉 benchmark 或改用 target=suite；
    - 要评测当前任务的分支，但草稿还没有父分支、或相对父分支还有改动：改为返回 create 卡片，并带上 follow（原来的操作意图），保存分支之后再继续；
    - scope 为 original 时，当前题目在评测目录里必须有一个可用分支，否则抛 ValueError；
    - tasks 给出时每个题号都要能在目录里找到，否则抛 Invalid，列出认不出的题号并说明 tasks 写题号、不写分支编号；
    - kind 为 suite、既没有题单也没有评测发布的题集：返回不带 plan 的 suite 卡片，只让用户挑选要加入本批的任务。

    例：对默认参数的草稿调 propose(draft, Action(kind='evaluate', scope='original'))，返回 "核对后启动评测。
    确认前不会调用评测模型。"
    和一张 evaluate 卡片：plan 的 cases 只有当前题目的一道原题对照，config 的 branches 是评测目录里这道题的那个分支。
    """
    req = draft.req
    # 没有当前题目（总览模式，draft 是 opencode/tools.py 里的 _NoTask，没有 current）：接入评测、为题集准备评测不需要题目，其余操作都需要。
    taskless = not hasattr(draft, 'current')
    # 没说针对谁时：本题模式是当前任务，总览模式没有当前题目，只能是题集。
    target = action.target or ('suite' if taskless else 'task')
    if action.kind == 'connect':
        return '选择项目内的题库，我会检查题面、可调参数、执行入口和评分方式。', dict(kind='connect', sources=sources.candidates())
    if action.kind == 'create':
        return '将当前参数保存为独立分支，原题和已有分支不变。', dict(kind='create')
    selection = req.selection if target == 'suite' else None
    benchmark = action.benchmark or (selection or {}).get('benchmark') or req.benchmark
    if selection and selection.get('benchmark') != benchmark:
        selection = None
    # 这几句原因都是写给用户看的，用领域错误（Invalid，422）而不是裸的 ValueError：工具接口只把领域错误的原因透给模型。
    if not benchmark:
        raise errors.Invalid('请说明要评测哪个评测（benchmark），或先在评测中心选定一个')
    if target == 'task' and (taskless or benchmark != req.benchmark):
        # 例：总览模式下调 prepare_evaluation(target='task', tasks=[…]) 走第一句，模型改成 target='suite' 就能过。
        if taskless:
            raise errors.Invalid('target=task 评的是当前打开的题目，只在"本题"模式下可用。要评某几道题，改用 target=suite 并用 tasks 点名题号；要评当前打开的这道题，请用户把助手切到"本题"模式。')
        raise errors.Invalid('现在打开的题目属于另一个评测。target=task 评的就是当前打开的这道题，去掉 benchmark 即可；要评别的评测，改用 target=suite。')
    if target == 'task' and action.scope != 'original' and (not req.parent_branch_id or draft.current['changes']):
        return '当前草稿还没有对应的独立分支。先确认创建，再核对评测计划。', dict(kind='create', follow=action.model_dump(exclude_none=True))
    # 请求从评测中心的当前请求（selection，只在 target 为 suite 时沿用）起步，再用操作意图里的字段逐项覆盖。
    config = dict(selection or {})
    config['benchmark'] = benchmark
    published = project.api.suites(benchmark)
    config.setdefault('suite', published[0]['id'] if published else catalog.CURRENT)
    if action.kind == 'suite' and target == 'task' and req.selection and req.selection.get('benchmark') == benchmark:
        config.update(req.selection)
    # 模型点名的题集优先于评测中心的请求和评测发布的第一个题集。
    if action.suite:
        config['suite'] = action.suite
    if target == 'task':
        if action.scope == 'original':
            pair = next((v for v in catalog.catalog(benchmark).values() if v['task'] == req.task_id), None)
            if not pair:
                raise errors.Invalid('此题还没有可用于原题对照的分支')
            config['branches'] = [pair['branch']]
        else:
            if action.kind == 'suite' and config.get('branches'):
                entries = catalog.catalog(benchmark)
                config['branches'] = [b for b in config['branches'] if b in entries and entries[b]['task'] != req.task_id] + [req.parent_branch_id]
            else:
                config['branches'] = [req.parent_branch_id]
    if action.tasks:
        rows = catalog.catalog(benchmark)
        by_task = {p['task']: p['branch'] for p in rows.values() if p['branch'] in (config.get('branches') or [])}
        for pair in rows.values():
            by_task.setdefault(pair['task'], pair['branch'])
        # 例：tasks 里写了分支编号（它以题号开头、多一截后缀）时这里列出它，模型换成 adam_list_tasks 列出的题号就能过。
        if unknown := [t for t in action.tasks if t not in by_task]:
            raise errors.Invalid(f'tasks 里有这个评测没有的题号：{"、".join(unknown)}。tasks 写题号（adam_list_tasks 列出的 task_id），不写分支编号；请核对后再试。')
        config['branches'] = [by_task[t] for t in action.tasks]
    for key in ('scope', 'harness', 'model', 'revision', 'repeats', 'concurrency'):
        if (value := getattr(action, key)) is not None:
            config[key] = value
    # 手动指定的预算：留空的项不算，由评测的声明取值。
    if action.overrides is not None and (overrides := action.overrides.model_dump(exclude_none=True)):
        config['overrides'] = overrides
    if action.kind == 'suite' and not config.get('branches') and not published:
        return '选择要加入本批的任务，原题集不会被覆盖。', dict(kind='suite', config=config)
    # 请求模型做最后一道校验（范围、上限、类型），计划由评测中心的同一条规则算出；卡片里的 config 是校验后的完整请求，再补上实际生效的框架、模型、范围、题单和 plan_key，用户确认后原样提交即可。
    request = center.Evaluation.model_validate(config)
    plan = center.plan_for(request)
    config = request.model_dump(exclude_none=True)
    config.update(harness=plan['config']['harness'], model=plan['config']['model'], scope=plan['scope'],
                  branches=[p['branch'] for p in plan['suite']['pairs']], plan_key=plan['plan_key'])
    return ('核对后启动评测。确认前不会调用评测模型。' if action.kind == 'evaluate' else '在评测中心调整本批题单。'), dict(
        kind=action.kind, config=config, plan=plan)
