"""原生试次轨迹的索引：按评测声明的输出布局找出某道题的每一次原生试次，为每条轨迹生成一条记录。

"原生试次"（trial）指评测自己的执行框架跑一道题的那一次。
Harbor 会在评测的 output/ 下为它建一个目录，里面放着评分（result.json）和智能体的轨迹（agent/ 下的轨迹文件）。
本模块只做"索引"，对外有两个函数：

- choices()：列出一道题的全部试次，供界面挑选；
- summary()：给出被选中那条轨迹的工具调用统计。

两者返回的都是很小的记录：编号、时间、分支、得分、工具名和次数。
轨迹文件在磁盘上的路径不写进记录，只用来计算编号；工具调用只统计名字，不读取命令参数、工具输出和模型推理。
这些内容只留在磁盘上的轨迹文件里。

布局由适配器用 trace_layout = (位置模式, 轨迹文件名) 声明，位置模式相对于 benchmarks/<评测>/output/。
以 Terminal-Bench 为例，一次运行和其中一个试次在磁盘上是这样：

    output/task-packages/runs/run-20261215T023058-490a0328/     一次运行：run.json 记录分支、配置和状态
    ├── run.json
    └── native/nginx-request-logging__RfVwKta/                 一个原生试次：目录名是 <题目 ID 前 32 个字符>__<随机后缀>
        ├── result.json                                         评分：task_name、verifier_result.rewards
        └── agent/trajectory.json                               轨迹：steps[].tool_calls[].function_name

Terminal-Bench 声明的位置模式里有 'task-packages/runs/*/native'，
  _trials 用它拼出查找模式 'task-packages/runs/*/native/nginx-request-logging*__*/agent/trajectory.json'，命中上面的轨迹文件，
  产出的记录是：

    {'id': '69329ae1f7b8c0726b4bec76', 'date': '2026-12-15T02:46:19+00:00',
     'branch': 'nginx-request-logging-hard-suite-v2.1-interaction', 'trial': 'RfVwKta', 'reward': 0.0}

summary() 在这条记录上再追加 'call_count': 35、'tools': {'bash_command': 35} 和 'last_tools'。

轨迹文件有两种格式，按文件名后缀区分：Harbor 的 .json，以及 SkillsBench 一类的 .jsonl 事件流，见 tool_names()。

以上是给界面用的索引，只取工具名。另有给助手"读全轨"用的一组读取函数（turns_of_steps、turns_of_events、turns_of_messages、read_turns）：
把一份原生轨迹读成同一种"句子"序列——题目、模型的思考、模型的回复、工具调用、工具的结果——命令参数、工具输出和推理文本都在里面。
句子只交给模型（Studio 的 adam_get_trajectory 工具，经适配器的 trial_transcript()），不进界面的接口。
"""

# 一句轨迹里各字段的含义（turns_of_* 的返回值）：
#   role       user（题目或用户说的话）、assistant（模型的一次思考、一段回复或一次工具调用）、tool（一次工具调用的结果）
#   text       说的话：题目、回复、工具的输出；思考句和工具调用句上是空串
#   reasoning  模型的思考
#   name       工具名（调用句和结果句上）
#   arguments  工具调用的参数，一项一个 key=value 的列表
#   call_id    调用的编号：调用句和它的结果句上是同一个值
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re

# 纳入索引的轨迹文件上限。
# summary() 会把整个文件读进内存，超过这个大小的轨迹直接跳过。
_MAX_BYTES = 16 * 1024 * 1024


def _inside(path: Path, root: Path) -> bool:
    """path 解析后仍在 root 之下，并且是一个普通文件。

    试次目录里可能有符号链接。
    链接指向 root（评测的 output/）之外时这里返回 False，调用方据此跳过它，所以索引不会读到评测产物目录之外的文件。
    """
    return path.resolve().is_relative_to(root) and path.is_file()


def _record(path: Path, root: Path):
    """读取试次旁边的小型 JSON 记录（result.json、run.json）并返回字典。

    这些记录都只有几 KB。
    文件不存在、越界、超过 2 MiB 或内容不是 JSON 对象时返回空字典，表示"没有可用信息"；
    调用方据此决定跳过还是放行，见 _trials 里对 run.json 的处理。
    """
    if not _inside(path, root) or path.stat().st_size > 2 * 1024 * 1024:
        return {}
    data = json.loads(path.read_bytes())
    return data if isinstance(data, dict) else {}


def _trials(benchmark, root, layouts, filename, task_id):
    """按 layouts 逐个位置查找 task_id 的轨迹文件，逐个产出 (轨迹文件路径, 索引记录)。

    以 Terminal-Bench 的题目 nginx-request-logging 为例，prefix 取题目 ID 的前 32 个字符，
      查找模式是 '{位置模式}/nginx-request-logging*__*/agent/trajectory.json'，也就是"以题目 ID 开头、后接 __ 和随机后缀" 的试次目录。
    每命中一个文件要过四道核对，任何一道不过就跳过这个文件：

    1. 文件在 root 之下（_inside）；
    2. 同目录 result.json 的 task_name 确实是这道题。
       目录名里只有题目 ID 的前 32 个字符，两个题目 ID 的前 32 个字符相同时靠这一步区分；task_name 可能写成 'terminal-bench/nginx-request-logging'，
         所以取最后一段；
    3. 文件非空且不超过 _MAX_BYTES；
    4. 再上一级的 run.json（如果有）记录的 task_id 也是这道题。
       封存目录里混放的其他题目的试次在这一步排除。

    读取过程中出现的异常（文件还没写完、JSON 残缺、链接失效）同样只是跳过当前文件：正在运行的评测随时会写出只写了一半的试次，它不能妨碍其他试次被列出。
    """
    # 试次目录名是 <题目 ID 前 32 个字符>__<随机后缀>。
    # 长题目会被截断，例如 board-material-update-timeline-excel 的试次目录是 board-material-update-timeline-e__XSx6LS4。
    prefix = task_id[:32].rstrip('-_')
    for layout in layouts:
        for path in root.glob(f'{layout}/{prefix}*__*/agent/{filename}'):
            try:
                if not _inside(path, root):
                    continue
                trial = path.parents[1]  # .../native/<题目>__<后缀>，即试次目录
                result = _record(trial / 'result.json', root)
                if (result.get('task_name') or '').split('/')[-1] != task_id:
                    continue
                stat = path.stat()
                if not 0 < stat.st_size <= _MAX_BYTES:
                    continue
                run = _record(trial.parents[1] / 'run.json', root)  # 试次目录的上两级是这次运行的目录
                if run.get('task_id') not in (None, task_id):  # 没有 run.json 时是 None，不拦
                    continue
                # 得分写在 verifier_result.rewards（Harbor 的格式）里，也可能写在顶层的 rewards 里，两处都看。
                rewards = (result.get('verifier_result') or {}).get('rewards') or result.get('rewards') or {}
                score = rewards.get('reward')
                branch = run.get('branch_id') or ''  # 没有 branch_id 或写法不规范时，记录里的分支记为 None
                # 编号由"评测 + 相对路径 + 修改时间 + 大小"算出。
                # 轨迹文件一旦被改写，编号随之改变，界面里留着的旧编号就对不上，summary() 会报"轨迹不存在或已更新"，而不会悄悄指向另一份内容。
                token = f'{benchmark}:{path.relative_to(root)}:{stat.st_mtime_ns}:{stat.st_size}'
                yield path, {
                    'id': sha256(token.encode()).hexdigest()[:24],
                    'date': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec='seconds'),
                    'branch': branch if re.fullmatch(r'[\w.-]{1,150}', branch) else None,
                    # 目录名里 __ 后面的随机后缀，如 RfVwKta。
                    # 界面上用它区分同一道题的不同试次。
                    'trial': trial.name.split('__')[-1][:12],
                    # 只接受有限的数值；NaN、字符串或缺失都记为 None。
                    'reward': score if type(score) in (int, float) and math.isfinite(score) else None,
                }
            except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
                # 一次未写完的原生运行不能妨碍选择其他试次。
                continue


def output_root(repo_root, benchmark):
    """评测全部生成物的根目录 <项目根>/benchmarks/<评测>/output；trace_layout 的位置模式都相对于它。"""
    return (Path(repo_root) / 'benchmarks' / benchmark / 'output').resolve()


def choices(repo_root, benchmark, task_id, layout):
    """一道题的全部试次记录，按时间从新到旧排列；同一个轨迹文件只列一次。
    界面上的试次选择列表直接用它。

    位置模式之间可能互相包含：例如某评测声明的现行布局 'runs/*/*/<日期>__<时间>' 也落在归档模式 '*/*/*/<日期>__<时间>' 之内，同一个文件会被两个模式各命中一次。
    编号由文件路径算出，同一个文件编号相同，所以按编号去重。
    例：choices(<项目根>, 'terminal-bench-2.1', 'nginx-request-logging', 适配器的 trace_layout) 返回的每一条都形如模块说明里的记录示例；没有留下轨迹的题目返回空列表。
    """
    layouts, filename = layout
    records, seen = [], set()
    for _, record in _trials(benchmark, output_root(repo_root, benchmark), layouts, filename, task_id):
        if record['id'] not in seen:
            seen.add(record['id'])
            records.append(record)
    return sorted(records, key=lambda r: r['date'], reverse=True)


def tool_names(path: Path):
    """按发生顺序产出一个轨迹文件里每次工具调用的名字。
    两种格式：

    - .jsonl（如 SkillsBench 的 acp_trajectory.jsonl）：每行一个事件，工具调用所在行的 type 是 'tool_call'，工具名在 kind 字段。
      例如 {"type": "tool_call", "kind": "read", "tool_call_id": "...", "status": "..."}。
    - .json（Harbor 的 trajectory.json）：顶层 steps 列表，每一步 tool_calls 里每一项的 function_name 是工具名。
      例如 {"function_name": "bash_command", "arguments": {...}, "tool_call_id": "..."}。

    只取名字；arguments 里的命令参数、工具输出和推理文本不读取。
    """
    if path.suffix == '.jsonl':
        with path.open('rb') as src:
            for line in src:
                if line.strip():
                    item = json.loads(line)
                    if item.get('type') == 'tool_call':
                        yield item.get('kind')
    else:
        for step in json.loads(path.read_bytes())['steps']:
            for call in step.get('tool_calls') or []:
                yield call.get('function_name')


def summary(repo_root, benchmark, task_id, trace_id, layout):
    """被选中试次的统计：在索引记录上追加 call_count、tools 和 last_tools。

    - call_count：工具调用总数；
    - tools：每个工具的调用次数，按次数从多到少列前 20 个；
    - last_tools：最后 24 次调用的工具名，按发生顺序。

    工具名只保留由 [a-zA-Z0-9_.-] 组成、不超过 48 个字符的，其余一律记作 'other'，所以返回的工具名都是受控的短标识，可以直接显示在界面上。
    以 Terminal-Bench 的试次 nginx-request-logging__RfVwKta 为例，返回值是：

        {'id': '69329ae1f7b8c0726b4bec76', 'date': '2026-12-15T02:46:19+00:00',
         'branch': 'nginx-request-logging-hard-suite-v2.1-interaction', 'trial': 'RfVwKta', 'reward': 0.0,
         'call_count': 35, 'tools': {'bash_command': 35}, 'last_tools': ['bash_command', ...]}

    找不到编号对应的轨迹、或轨迹文件读不出完整的事件时抛 ValueError，消息直接显示给用户：前者说明轨迹已被改写或删除，后者说明那次运行没有把轨迹写完整。
    """
    layouts, filename = layout
    for path, record in _trials(benchmark, output_root(repo_root, benchmark), layouts, filename, task_id):
        if record['id'] != trace_id:
            continue
        try:
            calls = [name if isinstance(name, str) and re.fullmatch('[a-zA-Z0-9_.-]{1,48}', name) else 'other'
                     for name in tool_names(path)]
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            raise ValueError('该试次的轨迹不完整，请选择另一条。') from None
        return {**record, 'call_count': len(calls), 'tools': dict(Counter(calls).most_common(20)),
                'last_tools': calls[-24:]}
    raise ValueError('轨迹不存在或已更新，请重新选择当前环境包的试次。')


def _turn(role, text='', reasoning='', name=None, arguments=None, call_id=None):
    """造一句轨迹；字段含义见文件开头。"""
    return {'role': role, 'text': text if isinstance(text, str) else '', 'reasoning': reasoning if isinstance(reasoning, str) else '',
            'name': name if isinstance(name, str) and name else None, 'arguments': arguments, 'call_id': call_id}


def _text_of(content) -> str:
    """把一段内容写成文字：字符串原样；由若干部分组成的（例：[{"type": "text", "text": "…"}]）把其中文字部分拼起来；None 是空串。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(_text_of(part.get('content') if isinstance(part, dict) and 'content' in part else part) for part in content)
    if isinstance(content, dict):
        return str(content.get('text') or '')
    return '' if content is None else str(content)


def arguments_items(value) -> list[str]:
    """工具调用的参数写成 key=value 的列表，一项一个参数；JSON 字符串先解开再写，嵌套的字典和列表写成 JSON，不是字典的原样算一项。
    例：{"command": "ls -la", "description": "列出文件"} 是 ['command=ls -la', 'description=列出文件']；'{"path": "a.txt"}' 是 ['path=a.txt']。
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value]
    # 参数值末尾的换行去掉：Terminal-Bench 的按键参数靠末尾一个换行表示按了回车，留着会让这一项空出一行。
    # 例：{"keystrokes": "ls -la /app\n", "duration": 0.1} 是 ['keystrokes=ls -la /app', 'duration=0.1']。
    if isinstance(value, dict):
        def shown(item):
            """一项参数的值：字符串去掉末尾的换行，嵌套的字典和列表写成 JSON。"""
            return item.rstrip('\n') if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return [f'{key}={item if isinstance(item, (int, float, bool)) or item is None else shown(item)}' for key, item in value.items()]
    return [] if value is None else [str(value).rstrip('\n')]


def turns_of_steps(steps):
    """Harbor 的 trajectory.json 的 steps 读成句子序列。
    每一步的 reasoning_content 是思考，message 是说的话（source 为 user 时是题目），tool_calls 是工具调用，observation.results 是它们的结果。
    例：一步是 {"source": "agent", "reasoning_content": "先看看目录", "tool_calls": [{"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": "ls"}}],
              "observation": {"results": [{"source_call_id": "c1", "content": "a.txt"}]}} 时依次产出
        思考句（先看看目录）、调用句（bash，command=ls）、结果句（bash，a.txt，call_id 是 c1）。
    """
    names = {}
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        if step.get('reasoning_content'):
            yield _turn('assistant', reasoning=step['reasoning_content'])
        if step.get('message'):
            # 环境自己说话的一步（例：容器里冒出来的提示）算作一条结果，不是模型说的。
            yield _turn('tool' if step.get('source') == 'environment' else 'user' if step.get('source') == 'user' else 'assistant', text=_text_of(step['message']))
        calls = [call for call in step.get('tool_calls') or [] if isinstance(call, dict)]
        for call in calls:
            names[call.get('tool_call_id')] = call.get('function_name')
            yield _turn('assistant', name=call.get('function_name'), arguments=arguments_items(call.get('arguments')), call_id=call.get('tool_call_id'))
        for result in ((step.get('observation') or {}).get('results') or []):
            if isinstance(result, dict):
                # 结果没写对应哪次调用时，算在这一步最后一次调用名下：终端类的执行框架一步连发几条按键，环境只回一段终端输出。
                # 例：一步有 call_0_1、call_0_2 两次调用，结果没有 source_call_id，结果句的 call_id 就是 call_0_2。
                call_id = result.get('source_call_id') or (calls[-1].get('tool_call_id') if calls else None)
                yield _turn('tool', text=_text_of(result.get('content')), call_id=call_id, name=names.get(call_id))


def turns_of_events(lines):
    """一行一个事件的轨迹（SkillsBench 的 acp_trajectory.jsonl）读成句子序列。
    user_message 是题目，agent_thought 是思考，agent_message 是回复；tool_call 是一次工具调用，它的 content 是这次调用的输出。
    例：一行是 {"type": "tool_call", "tool_call_id": "c1", "kind": "execute", "title": "bash", "status": "completed", "content": [{"type": "content", "content": {"type": "text", "text": "done"}}]} 时
        产出调用句（bash）和结果句（bash，done）。
    """
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        kind = item.get('type')
        if kind == 'user_message':
            yield _turn('user', text=_text_of(item.get('text')))
        elif kind == 'agent_thought':
            yield _turn('assistant', reasoning=_text_of(item.get('text')))
        elif kind == 'agent_message':
            yield _turn('assistant', text=_text_of(item.get('text')))
        elif kind == 'tool_call':
            title = item.get('title') or item.get('kind')
            yield _turn('assistant', name=title, call_id=item.get('tool_call_id'))
            yield _turn('tool', text=_text_of(item.get('content')), call_id=item.get('tool_call_id'), name=title)


def turns_of_messages(messages):
    """对话消息列表（OpenAI 的写法，例：τ²-bench 的 results.json 里一次模拟的 messages）读成句子序列。
    role 为 user 的是题目或用户说的话；assistant 的 content 是回复，raw_data 里模型给出的 reasoning_content 是思考，tool_calls 是工具调用；
    role 为 tool 的消息是一次调用的结果，它的 id 是那次调用的编号。
    """
    names = {}
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict):
            continue
        role = message.get('role')
        if role == 'tool':
            call_id = message.get('id') or message.get('tool_call_id')
            yield _turn('tool', text=_text_of(message.get('content')), call_id=call_id, name=names.get(call_id))
            continue
        if role not in ('user', 'assistant'):
            continue
        if role == 'assistant':
            choices = (message.get('raw_data') or {}).get('choices') if isinstance(message.get('raw_data'), dict) else None
            reasoning = ((choices or [{}])[0] or {}).get('message', {}).get('reasoning_content') if isinstance(choices, list) and choices else None
            if reasoning:
                yield _turn('assistant', reasoning=reasoning)
            if message.get('content'):
                yield _turn('assistant', text=_text_of(message['content']))
        elif message.get('content'):
            yield _turn('user', text=_text_of(message['content']))
        for call in message.get('tool_calls') or []:
            if not isinstance(call, dict):
                continue
            function = call.get('function') if isinstance(call.get('function'), dict) else call
            names[call.get('id')] = function.get('name')
            yield _turn('assistant', name=function.get('name'), arguments=arguments_items(function.get('arguments')), call_id=call.get('id'))


def read_turns(path: Path) -> list[dict]:
    """把一个轨迹文件读成句子序列：.jsonl 按事件流，其余按 Harbor 的 steps。
    例：Terminal-Bench 一个试次的 agent/trajectory.json 读出来是 [题目句, 思考句, 调用句, 结果句, …]。
    文件读不出、或 JSON 残缺时抛 OSError 或 ValueError，由调用方决定怎么说明。
    """
    if path.suffix == '.jsonl':
        with path.open('rb') as source:
            return list(turns_of_events(source))
    data = json.loads(path.read_bytes())
    return list(turns_of_steps(data.get('steps') if isinstance(data, dict) else None))
