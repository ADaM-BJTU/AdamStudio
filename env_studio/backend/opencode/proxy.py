"""浏览器到 OpenCode 服务的转发：/opencode/api/* 原样转给服务的 /api/*。

上游是前端（src/api/opencode.ts），下游是 opencode/process.py 的 SERVER。
前端因此和 Studio 同源：不用知道服务在哪个端口，也不持有服务的访问凭据——Studio 的登录校验照常生效，Basic 认证头由这里加上。

只放行前端用得到的接口（ALLOWED），在两处把凭据挡在浏览器之外（scrub，以及不放行直接返回配置的接口）。
另外处理模型：新建会话的请求里补上它（with_default_model）——用户上次在对话里选的模型，没选过时是配置里的默认模型——会话记录里才有当前用的推理档位；
用户改会话模型的请求成功后记住这次的选择（remember_model），下一个会话沿用它；
读会话的响应里也补上配置里的默认模型（with_default_model_in），早先没带模型建的会话同样显示得出当前的档位。
- /api/model、/api/model/default 的响应里带着解析后的 apiKey，/api/agent 的响应里带着 agent 配置的请求头，转发前删掉（scrub）；
- /api/provider、/api/config 这类直接返回配置和凭据的接口不在放行名单里，
  /api/session/{id}/shell 这类绕过 agent 权限确认直接执行命令的子接口也单独挡住（BLOCKED）；
- 后台任务面板用的接口按方法放行（EXTRA）：读任务列表、读后台 shell 命令的输出、停止一条后台 shell 命令。

事件流（/api/event）按块透传：上游来一块就写给浏览器一块，不缓冲。
"""
import asyncio
import json
import re

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import process, settings
from ..platform import errors

router = APIRouter()

#: 放行的接口：路径在 /api/ 之后的第一个分段。
ALLOWED = ('session', 'event', 'model', 'agent', 'permission', 'command', 'skill', 'project', 'location')
#: 返回会话信息、需要补上默认模型的接口（with_default_model_in）。
SESSION_INFO = re.compile(r'^session(/[^/]+)?$')
#: 改一个会话的模型：用户在对话里选了模型，请求成功后记住它（remember_model）。
MODEL_CHANGE = re.compile(r'^session/[^/]+/model$')
#: session 下不放行的子接口：不经 agent 的权限确认就执行命令、起终端或改环境。
BLOCKED = re.compile(r'^session/[^/]+/(shell|environment|background)(/|$)')
#: 按方法放行的接口：(请求方法, 路径的正则)。面板的"后台任务"用它们查看和停止正在运行的后台任务（子代理、后台 shell 命令）。
#:   experimental/job 和 shell 只许读，shell 另许 DELETE（停止一条命令，服务随即结束它）；别的写法不放行，例如直接执行命令的 POST /api/shell。
EXTRA = (
    ('GET', re.compile(r'^experimental/job$')),
    ('GET', re.compile(r'^shell(/[^/]+(/output)?)?$')),
    ('DELETE', re.compile(r'^shell/[^/]+$')),
)
#: 响应里要删掉凭据的接口（按 /api/ 之后的路径开头匹配）。
SCRUB = ('model', 'agent')

# 转发用的连接池和它指向的服务端口。服务重启后端口会变，下次转发时按需重建。
_client: httpx.AsyncClient | None = None
_port = 0


def allowed(path, method='GET'):
    """path 是 /api/ 之后的路径，method 是请求方法；在放行名单里、且不是被单独挡住的子接口时为真。

    例：'session/ses_1/message'、'event'、'model' 为真；'provider'、'config'、'session/ses_1/shell' 为假。
    后台任务面板用的接口按方法判断：GET 'experimental/job'、GET 'shell/sh_1/output'、DELETE 'shell/sh_1' 为真，POST 'shell' 为假。
    """
    if path.split('/', 1)[0] in ALLOWED and not BLOCKED.search(path):
        return True
    return any(method == verb and pattern.search(path) for verb, pattern in EXTRA)


def scrub(path, payload):
    """把 /api/model*、/api/agent* 的响应里不该给浏览器看的字段删掉，返回同一份内容。

    例：/api/model 的响应是 {"location": {...}, "data": [{"id": "solver", "settings": {"apiKey": "<凭据>", "baseURL": "..."}, "headers": {}, ...}]}，
      处理后那一项的 settings 里没有 apiKey，也没有 headers。
    每一项都删 settings.apiKey、headers、request 三处；data 是列表时逐项处理（/api/model），是单个对象时就处理它（/api/model/default、/api/agent/<id>）。
    """
    def clean(item):
        if not isinstance(item, dict):
            return
        if isinstance(item.get('settings'), dict):
            item['settings'].pop('apiKey', None)
        item.pop('headers', None)
        item.pop('request', None)
    items = payload.get('data') if isinstance(payload, dict) and 'data' in payload else payload
    for item in items if isinstance(items, list) else [items]:
        clean(item)
    return payload


def with_default_model(body: bytes) -> bytes:
    """给"新建会话"的请求补上模型，返回要转发的请求体。

    前端新建会话时不指定模型。服务本来会按配置里的默认模型处理，但会话记录里就不写模型，前端也就显示不出当前的推理档位。
    所以在这里显式写进请求：用户上次在对话里选的模型（settings.last_model，含推理档位），没选过时是配置里的默认模型（process.default_model）。
    例：请求体是 {"title": "新对话", "agent": "studio"} 时，用户上次选了低一档的模型就转发
        {"title": "新对话", "agent": "studio", "model": {"providerID": "baseline", "id": "solver", "variant": "low"}}，没选过时 model 是默认档位；
      请求里已经带了 model 时原样转发。
    请求体不是 JSON 对象、或模型配置读不出时也原样转发，由服务给出它自己的错误。
    """
    try:
        payload = json.loads(body or b'{}')
        if isinstance(payload, dict) and not payload.get('model'):
            return json.dumps({**payload, 'model': settings.last_model() or process.default_model()}, ensure_ascii=False).encode()
    except (ValueError, errors.StudioError):
        pass
    return body


def remember_model(body: bytes):
    """改会话模型的请求成功后，记住用户选的模型（settings.remember），新建会话时沿用它（见 with_default_model）。

    例：请求体是 {"model": {"providerID": "baseline", "id": "solver", "variant": "low"}} 时，之后新建的会话都用 solver 的 low 档；
      请求体里没有 model 这样的对象时什么都不记。
    """
    try:
        model = json.loads(body)['model']
    except (ValueError, KeyError, TypeError):
        return
    if isinstance(model, dict):
        settings.remember(model)


async def _pool():
    """取转发用的连接池；服务还没连过或重启后端口变了，就新建一个指向当前端口的。"""
    global _client, _port
    if _client is not None and _port != process.SERVER.port:
        await disconnect()
    if _client is None:
        _port = process.SERVER.port
        # 读不设超时：事件流的连接会一直开着。
        _client = httpx.AsyncClient(base_url=f'http://127.0.0.1:{_port}', timeout=httpx.Timeout(connect=5, read=None, write=60, pool=10))
    return _client


async def disconnect():
    """关闭连接池（Studio 退出时调用）。"""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def with_default_model_in(path: str, content: bytes) -> bytes:
    """给"读会话"的响应补上默认模型，返回要给浏览器的内容。

    会话不显式指定模型时服务按配置里的默认模型处理，但记录里不写模型（没有这个字段，或者为 null）。
    读会话列表和读单个会话时，把 process.default_model() 填进去，前端才知道当前用的是哪个推理档位。
    例：GET session/ses_1 的响应是 {"data": {"id": "ses_1", "title": "新对话", ..., "model": null}}，
      给浏览器的是 {"data": {"id": "ses_1", "title": "新对话", ..., "model": {"providerID": "baseline", "id": "solver", "variant": "high"}}}。
    只处理会话列表和单个会话这两个接口；内容不是 JSON、或模型配置读不出时原样返回。
    """
    if not SESSION_INFO.match(path) or content[:1] != b'{':
        return content
    try:
        payload = json.loads(content)
        model = process.default_model()
        items = payload.get('data') if isinstance(payload, dict) else None
        for item in items if isinstance(items, list) else [items]:
            if isinstance(item, dict) and isinstance(item.get('time'), dict) and not item.get('model'):
                item['model'] = model
        return json.dumps(payload, ensure_ascii=False).encode()
    except (ValueError, AttributeError, errors.StudioError):
        return content


# 不进 OpenAPI 文档：这一个函数挂在四个方法上，四个操作共用同一个 ID，生成文档时会告警。
@router.api_route('/opencode/api/{path:path}', methods=['GET', 'POST', 'PATCH', 'DELETE'], include_in_schema=False)
async def forward(path: str, request: Request):
    """把一次请求转给服务：带上服务自己的 Basic 认证头，查询串和请求体原样转发。

    没放行的接口回 404；服务连不上回 503；其余状态码、内容类型和内容都照服务的来。
    事件流用 StreamingResponse 一块一块地写，浏览器断开时随之关闭到服务的连接。
    """
    if not allowed(path, request.method):
        return JSONResponse({'detail': '这个接口没有开放'}, status_code=404)
    # 服务意外退出后由这一次调用把它拉起来；启动要几秒，所以放到线程里，不挡事件循环。
    await asyncio.to_thread(process.SERVER.ensure)
    client = await _pool()
    headers = {'Authorization': process.SERVER.auth()}
    if kind := request.headers.get('content-type'):
        headers['Content-Type'] = kind
    try:
        body = await request.body()
        upstream = await client.send(client.build_request(
            request.method, f'/api/{path}', params=request.query_params.multi_items(),
            content=with_default_model(body) if request.method == 'POST' and path == 'session' else body,
            headers=headers), stream=True)
    except httpx.HTTPError:
        return JSONResponse({'detail': '模型服务暂不可用，请稍后重试。'}, status_code=503)
    if upstream.headers.get('content-type', '').startswith('text/event-stream'):
        async def stream():
            """上游来一块就写一块；浏览器断开时 finally 里关闭到服务的连接。"""
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()
        return StreamingResponse(stream(), status_code=upstream.status_code, media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
    content = await upstream.aread()
    await upstream.aclose()
    # 改会话模型的请求成功（服务回 200 或 204）时记住这次的选择：下一个会话沿用它。
    if 200 <= upstream.status_code < 300 and request.method == 'POST' and MODEL_CHANGE.match(path):
        remember_model(body)
    if upstream.status_code == 200 and content[:1] in (b'{', b'['):
        if path.startswith(SCRUB):
            content = json.dumps(scrub(path, json.loads(content)), ensure_ascii=False).encode()
        content = with_default_model_in(path, content)
    return Response(content, status_code=upstream.status_code, media_type=upstream.headers.get('content-type'))
