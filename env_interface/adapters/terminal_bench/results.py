"""读取一次运行的产物：增量读取事件流与启动日志，列出可下载文件，汇总原生评分。

上游有两处：评测自带的题包网页经 service.TerminalBenchService 调用 trial_names()、read_stream()、files()；
runner.EvaluationRunner.execute() 在收尾时调用 collect_results()，把评分写进 run.json 的 results 与 summary。
一次运行的目录（output/task-packages/runs/<run_id>/）里与本模块相关的文件：

    ├── launch.log                              后台子进程的 stdout 与 stderr
    ├── codex-relay.jsonl                       Codex ACP 运行才有：宿主机中继的上游响应状态
    └── native/<试次>/                          一个原生试次（trial）
        ├── result.json                         Harbor 的评分与异常：verifier_result.rewards、exception_info 等
        ├── stage-receipts.json                 两阶段提交的回执（交互或综合分支才有）
        ├── agent/trajectory.json               Harbor 汇总的轨迹：steps[].tool_calls[]
        ├── agent/acp-events.jsonl              ACP 会话事件流，每行 {"event_type": ..., "payload": ...}
        ├── agent/codex-context.jsonl           Codex ACP 才有：容器内预算中继的事件，每行 {"event": ...}
        └── verifier/ctrf.json                  评分器输出的测试计数

read_stream() 的游标是文件字节偏移，只交付完整的行；调用方保存返回的 offset，下次传回即可续读。

ACP（Agent Client Protocol）是 Harbor 的运行器与容器内智能体之间的会话协议；acp-events.jsonl 按行记录会话里的事件。
"""
import json
import re
from pathlib import Path

from tools.records import read_json


def trial_names(directory):
    """一次运行的原生试次目录名，按目录名排序。

    试次目录是 native/ 下含 config.json 的子目录，例：['overfull-hbox__bTM79Zj']。
    native/ 自己的 config.json 在上一级，不算试次。
    """
    return [path.parent.name for path in sorted(directory.glob('native/*/config.json'))]


def record_metrics(directory):
    """为一次运行的每个原生试次写出效率指标（<试次目录>/metrics.json），返回写出了的试次目录名。

    runner.EvaluationRunner.execute() 在收尾时调用。
    协议、采集器和计价在 tools/metrics.py：record_trial() 按试次目录里的文件认执行框架（例：agent/dsh-home 下有会话日志是 deepseek-harness）。
    某个试次写不出来（例：这种执行框架还没有采集器）只在 stdout 打印一行原因（随 launch.log 保留），不影响其他试次，也不影响评分。
    例：run-20261215T023057-cd0fcb72 收尾后，native/cancel-async-tasks__wNabqgk/metrics.json 是一份 trial-metrics-v1 记录。
    """
    from tools.metrics import record_trial

    written = []
    for name in trial_names(directory):
        try:
            record_trial(directory / 'native' / name)
        except Exception as exc:
            print(f'效率指标未写出（{name}）：{type(exc).__name__}: {exc}', flush=True)
        else:
            written.append(name)
    return written


def read_stream(directory, kind='events', trial=None, offset=0):
    """从 offset 处读取一页内容，返回 {'items', 'offset', 'trial', 'more'}。

    kind 决定读哪个文件：'log' 读 launch.log，每个元素是一行文本，trial 为 None；'events'（默认）读试次的 agent/acp-events.jsonl，
      每个元素是解析后的 JSON 对象；其他值（'codex'）读试次的 agent/codex-context.jsonl，每个元素是未解析的一行文本。
    trial 是试次目录名，省略时取 trial_names() 的最后一项。
    offset 是字节位置；
    more 表示文件在返回的 offset 之后还有内容。

    每页最多 150 行，或读完一行后累计超过 1 MiB。
    例：对 run-20261213T033809-e2da6fcd 调用 read_stream(run, 'events') 得到 150 项、offset 68454、more=True；再以 offset=68454 调用一次，
      得到 150 项、offset 121024、more=True。

    还没有试次、或文件尚未生成时返回空页 {'items': [], 'offset': 0, ...}。
    offset 为负时按 0 处理；offset 超过文件大小时从头读。
    trial 不是这次运行的试次时抛 ValueError('运行中不存在这个 trial')。
    """
    if kind=='log':
        path=directory/'launch.log'
    else:
        names=trial_names(directory)
        trial=trial or (names[-1] if names else None)
        # 还没有任何试次：空页里 trial 记为 None，调用方据此知道没有可读的事件。
        if trial is None:return {'items':[],'offset':0,'trial':None,'more':False}
        if trial not in names:raise ValueError('运行中不存在这个 trial')
        # 'codex' 读容器内预算中继的事件，其余不是日志的 kind 都读 ACP 事件流。
        filename = 'codex-context.jsonl' if kind == 'codex' else 'acp-events.jsonl'
        path=directory/'native'/trial/'agent'/filename
    # 文件还没生成（Harbor 尚未写到那一步）时给空页，不让轮询报错。
    if not path.exists():return {'items':[],'offset':0,'trial':trial,'more':False}
    offset=max(0,int(offset));size=path.stat().st_size
    # offset 超过文件大小，说明文件被截短或换成了更短的一份：从头读。
    if offset>size:offset=0
    items=[]
    # 二进制 seek/tell 保证中文等多字节字符也能用同一游标准确续读。
    with path.open('rb') as stream:
        stream.seek(offset)
        for _ in range(150):
            start=stream.tell();line=stream.readline(16*1024*1024+1)
            if not line:break
            # 文件仍在写入时，留住半行供下轮读取，保持 JSON 事件完整。
            if not line.endswith(b'\n'):
                stream.seek(start);break
            value=line.decode('utf-8',errors='replace').rstrip('\n')
            if kind=='events':
                try:items.append(json.loads(value))
                # 不是 JSON 的行（写入被打断，或夹带了别的输出）包成 raw 事件，不让整页失败。
                except ValueError:items.append({'event_type':'raw','payload':value})
            else:items.append(value)
            # 单次最多 150 行，或完整读取一行后累计超过 1 MiB 时返回。
            if stream.tell()-offset>1024*1024:break
        position=stream.tell()
    # more 用读取前的 size 判断：这次读取期间新写入的内容留到下一页。
    return {'items':items,'offset':position,'trial':trial,'more':position<size}


def files(directory):
    """返回一次运行中可下载文件的相对路径列表。
    评测自带网页的下载入口只提供清单里的路径。

    前三项 run.json、launch.log、job-config.json 不检查是否存在，直接列出；codex-relay.jsonl 只在 Codex ACP 运行里有。
    每个试次列出已生成的固定文件（agent/ 下的轨迹与会话事件、verifier/ 下的评分输出、result.json）和 artifacts/ 下的全部文件。
    例：Codex ACP 运行 run-20261213T033809-e2da6fcd 的清单共 15 项，
      前四项是 'run.json'、'launch.log'、'job-config.json'、'codex-relay.jsonl'，之后是 'native/overfull-hbox__bTM79Zj/...'。
    """
    names=['run.json','launch.log','job-config.json']
    if (directory/'codex-relay.jsonl').is_file():names.append('codex-relay.jsonl')
    for trial in trial_names(directory):
        root=directory/'native'/trial
        for sub in ['agent/trajectory.json','agent/acp-events.jsonl','agent/acp-summary.json',
                    'agent/codex-context.jsonl','verifier/ctrf.json','verifier/audit.json',
                    'verifier/test-stdout.txt','result.json']:
            if (root/sub).is_file():names.append(f'native/{trial}/{sub}')
        for p in (root/'artifacts').rglob('*'):
            if p.is_file():names.append(str(p.relative_to(directory)))
    return names


def _native_json(path):
    """读取 Harbor 写出的 JSON：数值位置上的 [REDACTED] 换成 null，NaN 与 Infinity 记为 None。

    Harbor 导出结果和轨迹时把敏感字符串替换成 [REDACTED]，它出现在本应是数字的位置时文件不是合法 JSON。
    """
    # 正则只替换处在值位置的标记（前面是冒号、逗号或左括号，后面是逗号、右花括号或右方括号），
      # 字符串值里的 [REDACTED] 原样保留；parse_constant 把 NaN、Infinity 这类非标准常数记为 None。
    source = re.sub(r'([:\[,]\s*)\[REDACTED\](?=\s*[,}\]])', r'\1null', path.read_text())
    return json.loads(source, parse_constant=lambda _: None)


def _codex_diagnostics(trial, run_directory=None):
    """把 Codex ACP 运行的两份事件日志汇总成计数；不返回任何请求或响应的正文。

    trial 是试次目录。
    第一份是容器内的 agent/codex-context.jsonl（预算中继写的），每行一个事件，按 event 计数：
    forwarded 是转发的生成请求数，blocked 是超出上下文预算被拦下的请求数，response_status 按 HTTP 状态码计数，
      response_item 按条目类型计数（如 message、reasoning、custom_tool_call），upstream_error 是上游错误数，另有几项输入 token 计数重试的计数。
    第二份是运行目录的 codex-relay.jsonl（宿主机中继写的），统计 upstream_status 按状态码的次数和 upstream_connect_error 的次数。

    例：Codex ACP 试次 overfull-hbox__bTM79Zj 汇总出 request_count=58、response_statuses={'502': 30, '200': 28}、response_items={'message': 7, 'custom_tool_call': 28, 'reasoning': 39}、relay_upstream_statuses={'200': 86, '502': 30}。
    非 Codex 的运行没有这两份文件，各项是 0 或空。
    """
    path = trial / "agent/codex-context.jsonl"
    events = []
    if path.is_file():
        for line in path.read_text(errors="replace").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    statuses = {}
    tool_names = set()
    response_items = {}
    requests_with_tools = 0
    count_retries = count_recoveries = count_unavailable = 0
    last_count_outcome = None
    for event in events:
        kind = event.get("event")
        if kind == "response_status":
            status = str(event.get("status"))
            statuses[status] = statuses.get(status, 0) + 1
        elif kind == "forwarded":
            names = event.get("tools", [])
            if names:
                requests_with_tools += 1
                tool_names.update(map(str, names))
        elif kind == "count_retry":
            count_retries += 1
        elif kind == "count_succeeded":
            count_recoveries += bool(event.get("recovered"))
            last_count_outcome = "succeeded"
        elif kind == "count_unavailable":
            count_unavailable += 1
            last_count_outcome = "context_count_unavailable"
        elif kind == "count_rejected":
            last_count_outcome = "context_count_failed"
        elif kind == "response_item":
            item_type = str(event.get("item_type") or "unknown")
            response_items[item_type] = response_items.get(item_type, 0) + 1
    relay_statuses = {}
    relay_errors = 0
    relay_path = Path(run_directory) / "codex-relay.jsonl" if run_directory else None
    if relay_path and relay_path.is_file():
        for line in relay_path.read_text(errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") == "upstream_status":
                key = str(event.get("status"))
                relay_statuses[key] = relay_statuses.get(key, 0) + 1
            elif event.get("event") == "upstream_connect_error":
                relay_errors += 1
    return {
        "request_count": sum(event.get("event") == "forwarded" for event in events),
        "requests_with_tools": requests_with_tools,
        "tool_definitions": sorted(tool_names),
        "response_statuses": statuses,
        "response_items": response_items,
        "upstream_errors": sum(event.get("event") in {
            "upstream_error", "upstream_connect_error"} for event in events),
        "context_limit_blocks": sum(event.get("event") == "blocked" for event in events),
        # 保留历史失败次数，并用最后一次计数区分最终失败与随后恢复。
        "context_count_retries": count_retries,
        "context_count_recoveries": count_recoveries,
        "context_count_unavailable": count_unavailable,
        "last_context_count_outcome": last_count_outcome,
        "relay_upstream_statuses": relay_statuses,
        "relay_connect_errors": relay_errors,
    }


def collect_results(directory):
    """遍历 native/*/result.json，为每个原生试次汇总一行记录，返回列表；没有试次时返回 []。

    每行取自试次目录里的几个文件：reward 是 result.json 的 verifier_result.rewards.reward，
      error 与 error_message 来自它的 exception_info，token 用量来自它的 agent_result，
      steps 与 tool_calls 数的是 agent/trajectory.json，tests 是 verifier/ctrf.json 里的计数，receipts 是 stage-receipts.json，
      audit 是 verifier/audit.json，codex_diagnostics 见 _codex_diagnostics()。
    缺失的文件记为 None 或空列表。

    例：RRSI 运行 run-20261215T023058-490a0328 的唯一试次汇总为 {'trial': 'nginx-request-logging__RfVwKta', 'reward': 0.0, 'error': 'AgentTimeoutError', 'steps': 32, 'tool_calls': 35, 'error_message': 'Agent execution timed out after 900.0 seconds', 'input_tokens': 601763, 'cache_tokens': 544832, 'output_tokens': 32062, ...}。
    """
    results = []
    for path in sorted(directory.glob("native/*/result.json")):
        result = _native_json(path)
        metrics = result.get("agent_result") or {}
        error = result.get("exception_info") or {}
        rewards = (result.get("verifier_result") or {}).get("rewards") or {}
        trial = path.parent
        ctrf = trial / "verifier/ctrf.json"
        audit = trial / "verifier/audit.json"
        trajectory = trial / "agent/trajectory.json"
        steps = _native_json(trajectory).get("steps", []) if trajectory.exists() else []
        results.append({
            "trial": trial.name, "reward": rewards.get("reward"),
            "receipts": read_json(trial / 'stage-receipts.json') if (trial / 'stage-receipts.json').is_file() else [],
            "error": error.get("exception_type"), "error_message": error.get("exception_message"),
            "tests": read_json(ctrf).get("results", {}).get("summary") if ctrf.exists() else None,
            "steps": len(steps), "tool_calls": sum(len(step.get("tool_calls") or []) for step in steps),
            "input_tokens": metrics.get("n_input_tokens"), "cache_tokens": metrics.get("n_cache_tokens"),
            "output_tokens": metrics.get("n_output_tokens"), "audit": read_json(audit) if audit.exists() else None,
            "codex_diagnostics": _codex_diagnostics(trial, directory),
            "started_at": result.get("started_at"), "finished_at": result.get("finished_at"),
        })
    return results
