"""Studio 进程自己向托管的 OpenCode 服务提问，或者往一个对话里发通知。使用者是 workspace/explanation.py（题面解读）和 assistant/watch.py（评测通知）。

例：ask('preview', '<题面与参数的材料>') 的过程是
1. 新建一个用 preview agent 的会话，模型固定为配置里的默认模型和它的推理档位（见 identity()、default_model()）；
2. 发出提问；
3. 每 0.5 秒看一次会话，等它从忙变闲（会话的 time.idle 不早于 time.busy）；超过 timeout 秒就打断它，抛 ModelTimeout；
4. 取最后一条助手消息的文字：带着错误结束的回复抛 BadReply（原因里带着模型凭据时换成笼统的一句），没有文字也抛 BadReply；
5. 删除这个会话——题面解读有自己的缓存，不需要在服务的会话库里留痕。

提示词不在代码里：preview agent 的系统提示是项目根的 .opencode/agents/preview.md，用户消息由调用方拼好。
"""
import time

from .process import SERVER, configuration, default_model, model_keys
from ..platform import errors

GENERIC = 'adam助手未返回完整回复，请检查模型服务后重试。'
# 等服务回答的轮询间隔（秒）。
INTERVAL = 0.5


def ensure_idle():
    """切换 Studio 代码前同时检查前台对话与后台命令，模型服务未启动时不为检查而启动。"""
    if not SERVER.running():
        return
    for path in ('/api/session/active', '/api/experimental/job'):
        status, result = SERVER.call('GET', path)
        if status != 200 or not isinstance(result, dict) or not isinstance(result.get('data'), (dict, list)):
            raise errors.Conflict('暂时无法确认助手状态，请稍后重试。')
        if result['data']:
            raise errors.Conflict('助手正在执行任务，请等待回复和后台命令结束。')


def identity():
    """题面解读所用模型的身份 (模型 id, 推理档位, 接口地址)，只参与缓存 key 的计算。

    例：配置里默认模型是 baseline/solver#high、这个模型的 id 是 m、它的 provider 的 baseURL 是 https://example.invalid 时，
      返回 ('m', 'high', 'https://example.invalid')。
    配置读不出时换成 ModelUnavailable（503），消息面向题面解读的用户。
    """
    try:
        config = configuration()
        model = default_model()
        provider = config['provider'][model['providerID']]
        entry = provider['models'][model['id']]
        return entry.get('id') or model['id'], model.get('variant', ''), provider.get('options', {}).get('baseURL', '')
    except errors.StudioError:
        raise errors.ModelUnavailable('题面解释模型配置不可用。') from None


def notify(session, text, notice):
    """向一个已有的对话发一条通知（assistant/watch.py 的评测通知），不等它回答。

    通知和用户发的消息一样是对话里的一轮，模型据此回复。metadata.studio 沿用这个对话最近一条用户消息的（模式、题包草稿），
    助手因此还在原来的模式里；再加上 notice，前端据此把这一轮画成通知，不画成用户的话。
    对话正在执行时这条通知排在它之后（delivery 为 queue），空闲时立刻开始。
    抛错：
    - NotFound（404）：会话已经不存在；
    - ModelUnavailable（503）：服务没有接受这次请求。
    """
    if SERVER.request('GET', f'/api/session/{session}')[0] == 404:
        raise errors.NotFound('会话不存在')
    messages = (SERVER.request('GET', f'/api/session/{session}/message?limit=100')[1] or {}).get('data') or []
    studio = {'mode': 'overview'}
    for message in messages:
        found = (message.get('metadata') or {}).get('studio')
        if message.get('type') == 'user' and isinstance(found, dict):
            studio = found
            break
    running = (SERVER.call('GET', '/api/session/active')[1] or {}).get('data') or {}
    # 和前端发的消息同一个形状：metadata.studio 是助手的上下文（这里再加上 notice）。
    body = {'text': text, 'metadata': {'studio': {**studio, 'notice': notice}}}
    if session in running:
        body['delivery'] = 'queue'
    if SERVER.request('POST', f'/api/session/{session}/prompt', body)[0] != 200:
        raise errors.ModelUnavailable('模型服务暂不可用，请稍后重试。')


def ask(agent, text, timeout=150):
    """在一个新会话里用 agent 问一次 text，等它结束，返回回答的文字；然后删除会话。

    抛错：
    - ModelUnavailable（503）：服务起不来，或者服务没有接受这次请求；
    - ModelTimeout（504）：超过 timeout 秒没有回答（会话已被打断）；
    - BadReply（502）：这一轮以错误结束、最后一条助手消息没有文字，或者文字里出现了模型凭据本身。
      OpenCode 记下的错误原因原样放进消息，形如 adam助手返回错误：<原因>。
    """
    status, session = SERVER.request('POST', '/api/session', {'agent': agent, 'title': '题面解读', 'model': default_model()})
    if status != 200 or not isinstance(session, dict) or 'id' not in session.get('data', {}):
        raise errors.ModelUnavailable('模型服务暂不可用，请稍后重试。')
    session = session['data']['id']
    try:
        if SERVER.request('POST', f'/api/session/{session}/prompt', {'text': text})[0] != 200:
            raise errors.BadReply(GENERIC)
        deadline = time.monotonic() + timeout
        while True:
            info = SERVER.request('GET', f'/api/session/{session}')[1]
            stamps = (info or {}).get('data', {}).get('time', {})
            if 'idle' in stamps and stamps['idle'] >= stamps.get('busy', 0):
                break
            if time.monotonic() > deadline:
                SERVER.call('POST', f'/api/session/{session}/interrupt', {})
                raise errors.ModelTimeout('adam助手响应超时，请稍后重试。')
            time.sleep(INTERVAL)
        messages = SERVER.request('GET', f'/api/session/{session}/message')[1]['data']
    finally:
        SERVER.call('DELETE', f'/api/session/{session}')
    # 回答里若出现了凭据本身，宁可当作失败，也不把它返回给浏览器。
    keys = model_keys()
    for message in reversed(messages):
        if message.get('type') != 'assistant':
            continue
        error = message.get('error') or {}
        if error:
            reason = ' '.join(str(error.get('message', '')).split())
            raise errors.BadReply('adam助手返回错误：' + reason if reason and not any(key in reason for key in keys) else GENERIC)
        answer = ''.join(part.get('text', '') for part in message.get('content', []) if part.get('type') == 'text').strip()
        if not answer or any(key in answer for key in keys):
            raise errors.BadReply(GENERIC)
        return answer
    raise errors.BadReply(GENERIC)
