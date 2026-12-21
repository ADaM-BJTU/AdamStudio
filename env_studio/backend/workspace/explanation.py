"""只读解释当前公开题面；缓存和在途请求按有效预览隔离。

处在依赖方向的中间：上游是同包 packages.py 的 explain_preview（POST /api/preview/explanation）；
下游是 opencode/client.py（向 Studio 托管的 OpenCode 服务提问）和 project.api（取题包的清单）。
它是 workspace 里唯一调用模型的模块。

交给模型的是一段用户消息（_material）：题面原文、题包的标题与说明、每个参数的取值与选项说明、相对基准的变化、预设和约束，
  要什么就一次给全，不让模型靠猜；系统提示是项目根的 .opencode/agents/preview.md。
材料只取题包清单（可交给被评测的智能体的内容）和公开题面：
  不给评分材料、隐藏测试和凭据，名字像私有信息的参数（hidden_tests、answer_key 等）连取值带说明一起跳过（_PRIVATE）。
解释结果不进任何评测产物，只在 Studio 自己的缓存目录里留一份：

    <项目根>/cache/env-studio/preview-explanations/<sha256>.json     {"explanation": "中文 Markdown 正文"}

文件名是以下几项拼起来的 sha256：评测、题包、生效参数、父分支、变更、模型身份、用户消息全文、系统提示文件的内容（见 explain）。
题面、参数、模型或提示词变了，就是另一个文件，旧缓存自然失效。
相同 key 的并发请求只生成一次。
"""
from concurrent.futures import Future
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import Lock

from pydantic import BaseModel, ConfigDict, Field

from tools.records import read_json, write_json

from ..opencode import client
from ..platform import errors, project

# preview agent 的系统提示（项目级 agent 文件）。它只参与缓存 key 的计算：文件改了，旧缓存就不再命中。
SYSTEM_PROMPT = project.ROOT / '.opencode/agents/preview.md'

# 参数名里出现这些片段的视为私有或评分相关（例如 hidden_tests、answer_key、messages），它们的取值和说明都不交给模型。
_PRIVATE = re.compile(
    r'hidden|private|secret|scor|grad[ei]|verif|rubric|test|solution|answer|expected|ground_truth|'
    r'trace|trajectory|chat|messages|credential|api_key', re.I,
)
# 正在生成中的 key → Future：后到的相同请求等它的结果，而不是各自再调一次模型。
_pending: dict[str, Future] = {}
_lock = Lock()


class Explanation(BaseModel):
    """模型应返回的 JSON：只有 explanation 一个字段，内容是中文 Markdown 正文。

    str_strip_whitespace 加 min_length=1：去掉首尾空白后不能为空；extra='forbid'：多一个字段也算不合格。
    """
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    explanation: str = Field(min_length=1)


def _show(value):
    """把一个取值写成给模型看的字面：字符串原样，其余（数字、布尔、空值）用 JSON 的写法。"""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _changes(params, changes, body, spec):
    """从预览的 changes 里挑出可以交给模型的变化：{参数名: {before, after, before_label, after_label, description}}。

    对每个生效参数 name: after，只保留同时满足五条的：
    - 是题包清单里登记过的参数：清单没登记的生效参数不属于公开题包的内容，不给；
    - 确实变了：changes[name] 是带 before 的记录，且它的 after 等于当前值；
    - 名字不像私有信息（_PRIVATE）；
    - 新旧值都是标量：列表和字典不给；
    - 新旧值不同。
    再给前后两个取值配上选项的展示名，并附上取值说明：依次取新值那个选项的 description、参数的 effect。

    例：题包 cancel-async-tasks 选了 {"mode": "generated"}，预览的 changes 是
    {"mode": {"before": "original", "after": "generated", "layer": "initial_state"}}，返回
    {"mode": {"before": "original", "after": "generated", "before_label": "原题", "after_label": "生成分支", "description": "..."}}。
    """
    fields = {f['name']: f for f in spec.get('parameters', [])}
    public = {}
    for name, after in params.items():
        change = changes.get(name)
        if name not in fields or not isinstance(change, dict) or 'before' not in change or change.get('after') != after or _PRIVATE.search(name):
            continue
        before = change['before']
        if before == after or isinstance(before, (list, dict)) or isinstance(after, (list, dict)):
            continue
        labels = {o['value']: o.get('label') for o in fields[name].get('options') or []}
        option = next((o for o in fields[name].get('options') or [] if o['value'] == after), {})
        public[name] = dict(before=before, after=after, before_label=labels.get(before), after_label=labels.get(after),
                            description=option.get('description') or fields[name].get('effect'))
    return public


def _material(instruction, params, changes, body):
    """拼出交给模型的用户消息（Markdown）。

    依次是：题包（题号、标题、版本、说明）、公开题面、每个参数的取值与选项说明、预设、约束、当前生效的参数、相对基准的变化。
    例（节选）：

        ## 题包
        - 题号：cancel-async-tasks
        - 标题：异步任务取消
        ## 公开题面
        <题面原文>
        ## 参数与选项说明
        - **mode**（数据模式）：类型 select，默认 "original"。控制任务的数据来源。
          - `original` 原题：使用题库里的原始数据。
          - `generated` 生成分支：…
        ## 本次变化（相对原题默认值）
        - **mode**：原题 → 生成分支。…

    参数、选项、预设、约束都来自题包的清单（project.api.describe）；名字像私有信息的参数整项跳过。
    "当前生效的参数"只列清单里登记过、名字不像私有信息的参数：清单没登记的生效参数不属于公开题包的内容，不给。
    有父分支时基准写"父分支"，否则写"原题默认值"；没有任何可给的变化时写"与基准一致"。
    """
    spec = project.api.describe(body.benchmark, body.task_id)
    declared = {f['name'] for f in spec.get('parameters', [])}
    lines = ['## 题包', f'- 题号：{body.task_id}', f'- 标题：{_show(spec.get("title", ""))}', f'- 清单版本：{_show(spec.get("version", ""))}',
             f'- 说明：{_show(spec.get("description", ""))}', '', '## 公开题面', instruction, '', '## 参数与选项说明']
    for field in spec.get('parameters', []):
        if _PRIVATE.search(field['name']):
            continue
        facts = [f'类型 {_show(field.get("type"))}', f'默认 {_show(field.get("default"))}']
        for key, word in (('min', '最小'), ('max', '最大'), ('step', '步长')):
            if key in field:
                facts.append(f'{word} {_show(field[key])}')
        for key, word in (('requires', '依赖'), ('conflicts', '互斥')):
            if field.get(key):
                facts.append(f'{word} {json.dumps(field[key], ensure_ascii=False)}')
        title = f'**{field["name"]}**' + (f'（{field["label"]}）' if field.get('label') and field['label'] != field['name'] else '')
        lines.append(f'- {title}：' + '，'.join(facts) + '。' + (field.get('effect') or ''))
        for option in field.get('options') or []:
            note = f'`{_show(option["value"])}`' + (f' {option["label"]}' if option.get('label') and option['label'] != str(option['value']) else '')
            lines.append(f'  - {note}' + (f'：{option["description"]}' if option.get('description') else ''))
    lines += ['', '## 预设']
    # 预设只给名字和它设置的公开参数；question 是设计这个预设时考虑的问题，不给。
    for preset in spec.get('presets', []):
        values = {k: v for k, v in (preset.get('params') or {}).items() if k in declared and not _PRIVATE.search(k)}
        if values:
            lines.append(f'- {preset.get("label") or preset["id"]}：{json.dumps(values, ensure_ascii=False)}')
    if spec.get('constraints'):
        lines += ['', '## 约束', json.dumps(spec['constraints'], ensure_ascii=False, indent=1)]
    baseline = '父分支' if body.parent_branch_id else '原题默认值'
    shown = {k: v for k, v in params.items() if k in declared and not _PRIVATE.search(k)}
    lines += ['', f'## 当前生效的参数（相对{baseline}）', json.dumps(shown, ensure_ascii=False, indent=1),
              '', f'## 本次变化（相对{baseline}）']
    public = _changes(params, changes, body, spec)
    if public:
        for name, change in public.items():
            line = f'- **{name}**：{_show(change["before_label"] or change["before"])} → {_show(change["after_label"] or change["after"])}'
            lines.append(line + (f'。{change["description"]}' if change.get('description') else ''))
    else:
        lines.append('- 与基准一致')
    return '\n'.join(lines)


def _relax(text):
    """把 JSON 字符串里原样出现的换行、制表符等控制字符改成转义写法。

    模型偶尔把 Markdown 正文里的换行直接写成真实换行，而不是两个字符的 \\n，严格的 JSON 不接受字符串里的控制字符。
    字符串之外的控制字符本来就是空白，原样保留。
    例：'{"explanation":"第一行\\n第二行"}' 这里若含的是真实换行，返回把它写成 \\n 之后的文本，就能被 JSON 解析器接受。
    """
    escapes = {'\n': '\\n', '\r': '\\r', '\t': '\\t'}
    out, in_string, escaped = [], False, False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
            elif ord(ch) < 0x20:
                out.append(escapes.get(ch, f'\\u{ord(ch):04x}'))
                continue
        elif ch == '"':
            in_string = True
        out.append(ch)
    return ''.join(out)


def _parse(raw):
    """把模型的文字解析成 Explanation：去掉代码块围栏后先按严格的 JSON 解析，不合法时把字符串里的原始换行转义后再试一次。

    两种写法都不合法时抛 ValueError（pydantic 的校验错误），由 _generate 换成给用户看的那句话。
    """
    # 模型偶尔不顾要求，把 JSON 包在代码块围栏里：先去掉围栏再解析。
    fenced = re.fullmatch(r'\s*```[\w-]*\s*\n?(.*?)\n?```\s*', raw, re.S)
    text = fenced.group(1) if fenced else raw
    try:
        return Explanation.model_validate_json(text)
    except ValueError:
        return Explanation.model_validate_json(_relax(text))


def _generate(path, material):
    """先读缓存文件 path；读不到就向 preview agent 提问生成，成功后写回缓存。返回 Explanation。

    - 缓存读不出或损坏、缓存写不进，都不影响返回：缓存只是省一次调用。
    - client.ask() 抛出的领域错误按原状态码换成题面解读的说法：503、504 各一句，其余（例如 502）归为 "模型未返回有效的题面解释"。
      模型固定为项目默认求解模型和它的默认推理强度（opencode/client.py 的 default_model）。
    - 模型的文字经 _parse 仍不是 {"explanation": "..."} 这个形状时抛 BadReply（502）。
      只接 ValueError（pydantic 校验失败是它的子类）：TypeError 这类是代码错误，不在这里包装成模型的问题，让它带着堆栈暴露出来。
    """
    try:
        return Explanation.model_validate(read_json(path))
    except (OSError, ValueError):
        pass  # 缓存缺失或损坏不影响生成。
    try:
        raw = client.ask('preview', material)
    except errors.StudioError as exc:
        detail = {503: '题面解释模型暂不可用。', 504: '题面解释超时，请稍后重试。'}
        raise errors.failure(exc.status, detail.get(exc.status, '模型未返回有效的题面解释。')) from None
    try:
        result = _parse(raw)
    except ValueError:
        raise errors.BadReply('模型返回的题面解释格式不正确，请重试。') from None
    try:
        write_json(path, result.model_dump())
    except (OSError, ValueError):
        pass  # 缓存不可写时仍返回本次结果。
    return result


def explain(body, view):
    """解释一份预览并返回 Explanation；相同的（题包、参数、父分支、变更、模型、提示）只生成一次。

    view 是 packages.preview() 的返回，必须有非空的 instruction，否则抛 Invalid（422）。
    key 是
    [评测, 题包, 生效参数, 父分支, 变更, 模型身份, 用户消息全文, 系统提示文件的内容] 的 sha256，缓存文件和 _pending 都按它区分。

    并发：第一个到达的请求在 _pending 里登记一个 Future 并负责生成；后到的相同 key 等 Future 的结果——成功时拿到同一份 Explanation，失败时得到同一个异常。
    负责生成的请求无论成败都在 finally 里删掉登记，下一次请求会重来。
    """
    instruction = view.get('instruction')
    if not isinstance(instruction, str) or not instruction.strip():
        raise errors.Invalid('当前预览没有可解释的公开题面。')
    changes = view.get('changes') or {}
    material = _material(instruction, view['params'], changes, body)
    try:
        system = SYSTEM_PROMPT.read_text(encoding='utf-8')
    except OSError:
        system = ''
    # 提示全文参与哈希，提示版本变化自动失效；配置和父分支标识只参与本地计算。
    identity = [body.benchmark, body.task_id, view['params'], body.parent_branch_id, changes, client.identity(), material, system]
    key = sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    path = project.CACHE / 'preview-explanations' / f'{key}.json'
    future = Future()
    # 锁只保护 _pending 这张表；登记之后就释放，模型调用（opencode/client.py 里限时 150 秒）不在锁里进行。
    with _lock:
        pending = _pending.setdefault(key, future)
    # 已经有相同的请求在生成：等它的结果，不再调模型。
    if pending is not future:
        return pending.result()
    try:
        result = _generate(path, material)
        future.set_result(result)
        return result
    except Exception as exc:
        future.set_exception(exc)
        raise
    finally:
        with _lock:
            del _pending[key]
