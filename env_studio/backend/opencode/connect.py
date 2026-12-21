"""/connect：给 adam 助手连接模型服务的页面所用的接口（前端是 features/Connect.tsx）。

助手能用的模型来自两类地方，这里把两类都接上：
- 助手服务内置的服务（服务自带的清单，两百多个）：用登录授权（OAuth）或 API Key 连接；
  连上之后模型清单由服务自己给出，Studio 里不写任何服务商和模型的名字，页面上的清单都读自服务；
- 自定义接口：填 Base URL 和 API Key，拉取模型清单后选一个用；接口协议二选一：Chat Completions（任何 OpenAI 兼容的接口）或 Responses API（OpenAI 的 Responses 接口）。

三种方式最后都落到 env_studio/opencode.json（字段见 opencode/process.py 的 configuration()）：
- 内置服务：服务的 id 记进 enabled_providers；用 API Key 连的再写 provider.<id>.options.apiKey = "{env:变量名}"；
- 自定义接口：provider.<名字> 下写 npm 包（由接口协议决定，见 PACKAGES）、接口地址、凭据的引用，以及选中的模型的声明；
- 选好的模型写进 model，并记为用户上次的选择（opencode/settings.py 的 remember），新开的对话立即用它。

凭据的去处：
- API Key 只写项目根的 .env（一行 ADAM_<名字>_API_KEY='…'，其余的行原样保留），配置里只放引用；
  同时放进 Studio 进程的环境，服务启动时经 model_env() 取走；
- 登录授权得到的令牌由助手服务自己保存在它的数据目录里，Studio 不经手，只在页面里显示它的标签。

联网检索是同一页上的可选项（服务的声明见 opencode/process.py 的 WEB）：页面上只填 Exa 的 API Key，这里把它写进 .env 和 Studio 进程的环境（变量 EXA_API_KEY），
页面填了密钥时先向 Exa 发一次搜索验证它（_check_web：连上和列出工具都不查密钥），再把联网服务的声明写进配置的 mcp.servers，
然后让助手服务按新配置重启（opencode/settings.py 的 store），新开的对话里就有联网搜索和访问网页两个工具。
服务地址、开哪些工具、密钥放在哪个请求头都由产品定，不让用户或助手手写这一段；关闭只是把这一项从配置里拿掉，密钥留着。

例：页面保存一个自定义接口，请求是
    POST /api/connect/custom {"name": "office", "base_url": "http://<接口地址>/v1", "api_key": "<密钥>", "model": "vendor/alpha-1", "protocol": "chat"}
之后 .env 里多了 ADAM_OFFICE_API_KEY='<密钥>'，env_studio/opencode.json 里多了
    "enabled_providers": […, "office"], "model": "office/vendor-alpha-1",
    "provider": {"office": {"npm": "@ai-sdk/openai-compatible", "name": "office",
                            "options": {"baseURL": "http://<接口地址>/v1", "apiKey": "{env:ADAM_OFFICE_API_KEY}"},
                            "models": {"vendor-alpha-1": {"id": "vendor/alpha-1", "name": "vendor/alpha-1", "tool_call": true,
                                                          "limit": {"context": 128000, "output": 8000}}}}}
protocol 是 "responses" 时只有一处不同：npm 包是 "@ai-sdk/openai"，助手服务请求 <Base URL>/responses 而不是 /chat/completions。

登录授权要由助手服务自己去连授权服务器，这段时间它按登录模式启动（见 opencode/process.py 的 Host.ensure）。
例：页面点开始登录 → POST /api/connect/oauth/start → 浏览器打开返回的地址 →
    页面每两秒问一次 GET /api/connect/oauth/status → 状态到了终态时显示结果，服务回到普通模式，页面列出这个服务的模型。
"""
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from ..platform import errors, project
from . import process, settings

router = APIRouter(prefix='/api/connect')

#: 自定义接口在配置里用的包，按接口协议选：Chat Completions（任何 OpenAI 兼容的接口）走 openai-compatible，Responses API 走 openai。
#: 助手服务对两种接口都是原生支持的，包决定了它请求哪一种：选错了，它就会去请求接口没有的那一种。
#: 例：只提供 Responses API 的接口配成 openai-compatible 时，服务请求 <Base URL>/chat/completions，得到 404。
PACKAGES = {'chat': '@ai-sdk/openai-compatible', 'responses': '@ai-sdk/openai'}
#: 通道名（自定义接口的名字）允许的样子：字母或数字开头，之后是字母、数字、点、下划线、短横线，最长 64 个字符。
#: 它会成为配置里 provider 的键和 .env 变量名的一部分。
IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
#: 模型在接口那里的名字：1 到 200 个可见字符，不带空白和 #（# 在配置里隔开推理档位）。
MODEL = re.compile(r'[^\s#]{1,200}')
#: API Key 允许的样子：1 到 512 个可见字符。不能有单引号：写进 .env 时值是用单引号包住的。
SECRET = re.compile(r"[^\s']{1,512}")
#: 模型在配置里的键由它在接口那里的名字改写而来：这几类之外的字符（例：斜杠）换成短横线。
KEY = re.compile(r'[^A-Za-z0-9._-]+')
#: 页面没填窗口时先按这个数声明模型的上下文窗口和最大输出（tokens 数），之后可以在上下文浮窗里改。
DEFAULT_CONTEXT, DEFAULT_OUTPUT = 128000, 8000
#: 窗口和最大输出的下限（tokens 数）。
LEAST = 1024
#: 拉取一个接口的模型清单最多等多久（秒）。
PROBE_SECONDS = 20
#: 验证联网检索的密钥（向 Exa 发一次搜索）最多等这么久（秒）。
CHECK_SECONDS = 20
#: 向外面的接口发请求时报的 User-Agent。
USER_AGENT = 'Adam-Studio'
#: 一次拉取最多列出的模型个数。
MODEL_LIMIT = 2000
#: 进行中的登录尝试，只记在内存里：尝试编号 → {integration, url, instructions, paste}。Studio 重启后页面重新发起一次即可。
_attempts: dict[str, dict] = {}
#: 已经结束的登录尝试的结果：尝试编号 → {integration, outcome}。页面可能比后台晚一步来问状态，结果留一会儿给它取。
_results: dict[str, dict] = {}
#: 留多少个已结束的尝试的结果。
KEPT = 20
#: 后台盯着一次登录尝试最多盯这么久（秒）：和登录模式的窗口一样长。
WATCH = 15 * 60


class _Body(BaseModel):
    """这里的请求体都不多不少：多出来的字段拒收，类型不对也不替用户转换。"""

    model_config = ConfigDict(extra='forbid', strict=True)


class Probe(_Body):
    """拉取模型清单。api_key 留空、channel 是一个保存过的通道时用那个通道已保存的密钥；proxy 为真时经 Studio 的代理去请求。"""

    base_url: str
    api_key: str = ''
    proxy: bool = False
    channel: str = ''


class Custom(_Body):
    """保存自定义接口。protocol 是接口的协议：chat 是 Chat Completions（不写就是它），responses 是 Responses API；
    context、output 填 0 时用默认值；use 为真时保存后让 Adam 用这个模型。"""

    name: str
    label: str = ''
    base_url: str
    api_key: str = ''
    proxy: bool = False
    model: str
    protocol: str = 'chat'
    context: int = 0
    output: int = 0
    use: bool = True


class Key(_Body):
    """用 API Key 连接内置服务。answer 是这种连接方式除密钥外还要填的字段（服务自己的清单里给出的）。"""

    integration: str
    key: str
    answer: dict[str, str] = {}


class Login(_Body):
    """发起登录授权。method 是这种登录方式在服务的清单里的编号。"""

    integration: str
    method: str
    answer: dict[str, str] = {}


class Attempt(_Body):
    """一次登录尝试：服务名和尝试编号，都来自 POST /api/connect/oauth/start 的响应。"""

    integration: str
    attempt: str


class Paste(Attempt):
    """把登录完成后浏览器地址栏里的完整地址交给服务（start 的响应里 paste 为真时才要这样做）。"""

    code: str


class Select(_Body):
    """选好一个模型：服务名、模型名，以及推理档位（可以不写，不写就是服务的默认档位）。"""

    provider: str
    model: str
    variant: str = ''


class Remove(_Body):
    """移除一个服务。"""

    provider: str


class Web(_Body):
    """开启或关闭联网检索。api_key 只在开启时用：留空而之前保存过（或启动 Studio 的环境里本来就有）就沿用。"""

    enabled: bool
    api_key: str = ''


def _service(method, path, body=None):
    """向助手服务发一次请求（服务没在运行会先被拉起），返回它给的 data；服务自己报错时换成 BadReply（502），消息取它给的 message。"""
    status, reply = process.SERVER.request(method, path, body, timeout=60)
    data = reply.get('data') if isinstance(reply, dict) and 'data' in reply else reply
    if status >= 400:
        message = data.get('message') if isinstance(data, dict) else None
        text = '助手服务：' + message.strip()[:300] if isinstance(message, str) and message.strip() else f'助手服务没有完成这次请求（HTTP {status}）。'
        raise errors.BadReply(text)
    return data


def _integrations():
    """助手服务内置的服务清单，每项 {id, name, methods, connections}（见 _services 和 _way）。"""
    rows = _service('GET', '/api/integration')
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)] if isinstance(rows, list) else []


def _integration(name):
    """清单里的一个服务；清单里没有它时抛 NotFound。"""
    for row in _integrations():
        if row['id'] == name:
            return row
    raise errors.NotFound('助手服务的清单里没有这个服务。')


def _method(integration, kind, identifier=None):
    """一个服务的某种连接方式（key 或 oauth）；oauth 方式还要对上编号。找不到时抛 Invalid。"""
    for method in integration.get('methods') or []:
        if isinstance(method, dict) and method.get('type') == kind and (kind != 'oauth' or method.get('id') == identifier):
            return method
    raise errors.Invalid('这个服务没有这种连接方式。')


def _brief(row):
    """服务给出的一个模型，只留页面要用的：所在的服务、模型在配置里的键（id）、接口认它的名字（model_id）、显示名、推理档位、上下文窗口和最大输出。"""
    limit = row.get('limit') if isinstance(row.get('limit'), dict) else {}
    return {'provider': row.get('providerID'), 'id': row.get('id'), 'model_id': row.get('modelID') or row.get('id'), 'name': row.get('name') or row.get('id'),
            'variants': [variant.get('id') for variant in row.get('variants') or [] if isinstance(variant, dict) and variant.get('id')],
            'context': limit.get('context'), 'output': limit.get('output')}


def _models(provider=None):
    """助手服务此刻给出的对话模型（给了服务名时只要这个服务的）。
    服务只给出连上了的服务的模型：服务在 enabled_providers 里，而且它有凭据。
    """
    rows = _service('GET', '/api/model')
    chosen = [row for row in rows if isinstance(row, dict) and row.get('type', 'chat') == 'chat' and row.get('enabled', True)
              and (provider is None or row.get('providerID') == provider)] if isinstance(rows, list) else []
    return [_brief(row) for row in chosen]


def _config():
    """读出配置（env_studio/opencode.json），只要求 provider 是对象、enabled_providers 是列表：
    页面要能在配置还不完整时打开（例：还没有一个能用的默认模型），保存时再逐项补齐。
    """
    config = process.read()
    for key, kind in (('provider', dict), ('enabled_providers', list)):
        if not isinstance(config.get(key), kind):
            raise errors.ModelUnavailable('请检查 ' + process.CONFIG + ' 里的 ' + key + '。')
    return config


def _enabled(config):
    """配置里启用的服务（enabled_providers 里的字符串项）。"""
    return [name for name in config['enabled_providers'] if isinstance(name, str)]


def _default(config):
    """配置里的默认模型属于哪个服务（model 是 <服务>/<模型>#<档位>）；没有 model 时是 None。"""
    model = config.get('model')
    return model.partition('#')[0].partition('/')[0] if isinstance(model, str) and model else None


def _way(method):
    """一种连接方式：label 是服务给的叫法，fields 是要用户填的字段（藏起来的不算，例：带默认值的内部地址），每个只留页面要用的项。"""
    fields = [_field(field) for field in method.get('form') or [] if isinstance(field, dict) and not field.get('hidden')]
    return {'id': method.get('id'), 'label': method.get('label') or '', 'fields': fields}


def _field(field):
    """表单里的一个字段：key 是名字，title 是标题，required 说明必填，options 是可选项（{value, label}），when 是"什么时候才填"的条件。"""
    return {key: field[key] for key in ('key', 'title', 'description', 'required', 'placeholder', 'default', 'options', 'when') if field.get(key) is not None}


def _services(integrations, config):
    """可以在这里连接的内置服务：带登录授权或 API Key 方式的，连同每种方式要填的字段。
    例：返回的一项是
        {"id": "acme", "name": "Acme", "enabled": false,
         "logins": [{"id": "browser", "label": "Login with Acme", "fields": []}],
         "key": {"id": null, "label": "API Key", "fields": [{"key": "account", "title": "Acme account", "required": true}]}}
    """
    enabled = _enabled(config)
    services = []
    for row in integrations:
        logins = [_way(method) for method in row.get('methods') or [] if isinstance(method, dict) and method.get('type') == 'oauth']
        keys = [_way(method) for method in row.get('methods') or [] if isinstance(method, dict) and method.get('type') == 'key']
        if logins or keys:
            services.append({'id': row['id'], 'name': row.get('name') or row['id'], 'enabled': row['id'] in enabled,
                             'logins': logins, 'key': keys[0] if keys else None})
    return services


def _channels(config, integrations, models, default):
    """配置里启用的服务，每个带着它此刻可用的模型和连接方式。例：一项是
        {"id": "office", "name": "office", "kind": "custom", "protocol": "chat", "base_url": "http://<接口地址>/v1",
         "has_key": true, "through_proxy": false, "logins": [], "default": true, "models": [{"provider": "office", "id": "vendor-alpha-1", …}]}
    - kind：custom 是自定义接口（通道里写了 npm 包），key 是用 API Key 连的内置服务，login 是登录授权连的，none 是启用了但还没有凭据；
    - protocol：自定义接口的协议，chat 是 Chat Completions，responses 是 Responses API；别的通道都是 chat；
    - has_key：.env 里有它的 API Key；through_proxy：这条通道经 Studio 的代理转发；
    - logins：助手服务里这个服务的凭据（登录授权的令牌也在其中），只有标签和方式，没有值；
    - default：配置里的默认模型是不是它的。
    """
    rows = {row['id']: row for row in integrations}
    channels = []
    for name in _enabled(config):
        entry = config['provider'].get(name)
        entry = entry if isinstance(entry, dict) else {}
        options = entry.get('options') if isinstance(entry.get('options'), dict) else {}
        references = process.REFERENCE.findall(options['apiKey']) if isinstance(options.get('apiKey'), str) else []
        logins = [{'id': item.get('id'), 'label': item.get('label') or '', 'method': item.get('method')}
                  for item in (rows.get(name) or {}).get('connections') or [] if isinstance(item, dict) and item.get('type') == 'credential']
        kind = 'custom' if entry.get('npm') else 'key' if references else 'login' if logins else 'none'
        channels.append({
            'id': name, 'name': entry.get('name') or (rows.get(name) or {}).get('name') or name, 'kind': kind,
            'protocol': 'responses' if entry.get('npm') == PACKAGES['responses'] else 'chat',
            'base_url': options['baseURL'] if entry.get('npm') and isinstance(options.get('baseURL'), str) else None,
            'has_key': bool(references) and all(os.environ.get(reference) for reference in references),
            'through_proxy': bool(options.get('proxy')), 'logins': logins, 'default': default == name,
            'models': [model for model in models if model['provider'] == name],
        })
    return channels


def _in_file(name):
    """项目根的 .env 里这个变量有没有值。只回答有没有，不返回值。
    例：.env 里是 EXA_API_KEY='…' 时 _in_file('EXA_API_KEY') 为真；是 EXA_API_KEY='' 或者没有这一行时为假。
    """
    path = project.ROOT / '.env'
    try:
        text = path.read_text(encoding='utf-8', errors='surrogateescape')
    except OSError:
        return False
    line = re.compile(r'^(?:export[ \t]+)?' + re.escape(name) + r'[ \t]*=(.*)$', re.M)
    return any(match[1].strip().strip("'\"") for match in line.finditer(text))


def _web_status():
    """问助手服务联网服务连上了没有，返回 {status, error}：status 是服务自己的说法（connected、pending、failed、needs_auth 等），
    error 是它给的失败原因（没有时是 None）；服务还没报告这一项时整体是 None。
    例：服务回的是 [{"name": "exa", "status": {"status": "connected"}, …}] 时返回 {"status": "connected", "error": None}。
    连上了只说明够得着 Exa：它要真搜一次才查密钥（见 _check_web），所以这里不替用户判断密钥对不对。
    """
    rows = _service('GET', '/api/mcp')
    if not isinstance(rows, list):
        return None
    row = next((row for row in rows if isinstance(row, dict) and row.get('name') == process.WEB_NAME), None)
    state = row.get('status') if isinstance(row, dict) and isinstance(row.get('status'), dict) else None
    return {'status': state.get('status'), 'error': state.get('error')} if state else None


def _web(config, status=None):
    """联网检索的状态：{enabled, has_key, in_file, status, error}。
    - enabled：配置里登记着联网服务（process.web）；has_key：Studio 进程的环境里有它的密钥；in_file：.env 里有它的值；
    - status、error：助手服务报告的连接情况和失败原因（见 _web_status），没开启时都是 None。
    例：刚填完密钥、服务重启完时是 {"enabled": true, "has_key": true, "in_file": true, "status": "connected", "error": None}。
    has_key 为真而 in_file 为假：密钥来自启动 Studio 的环境（例：终端里导出过），开启时会把它存进 .env。
    """
    variable = process.WEB_VARIABLE
    registered = process.web(config) is not None
    state = status if registered else None
    return {'enabled': registered, 'has_key': bool(os.environ.get(variable)), 'in_file': _in_file(variable),
            'status': state['status'] if state else None, 'error': state['error'] if state else None}


def _check_web(key):
    """页面上填了联网检索的密钥时，向 Exa 发一次搜索来验证它：连上、列出工具这两步 Exa 都不查密钥，只有真搜一次才知道对不对。
    例：密钥不对时 Exa 回 "web_search_exa error (401): Invalid API key. …"，这里抛 Invalid（422），什么都不保存。
    Exa 明确拒绝密钥时抛 Invalid，消息只带它说的那一句原因；别的错误（限流之类）、连不上 Exa、或者它没有在 CHECK_SECONDS 秒内回答时
    返回一句说明（这时不拦着保存，之后状态行会显示连没连上），密钥可用时返回 None。
    和助手服务一样直连 Exa、不经代理：服务就是这样连的，这里够不着，服务多半也够不着。
    """
    payload = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
               'params': {'name': 'web_search_exa', 'arguments': {'query': 'connectivity check', 'numResults': 1}}}
    call = urllib.request.Request(process.WEB['url'], data=json.dumps(payload).encode(), headers={
        'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream', 'x-api-key': key,
        # Exa 的边缘节点按 User-Agent 拦截：Python 默认的 Python-urllib 会被拒（Cloudflare 的 Error 1010，HTTP 403），所以报自己的名字。
        'User-Agent': USER_AGENT})
    # 回复可能是 JSON，也可能是 SSE（每条消息一行 "data: {...}"）。
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(call, timeout=CHECK_SECONDS) as response:
            body = response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise errors.Invalid(f'Exa 拒绝了这个 API Key（HTTP {exc.code}），请核对后重新填写。') from None
        return f'暂时验证不了这把密钥（Exa 回了 HTTP {exc.code}），先保存了；密钥不对时搜索会报错。'
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        return '这台机器现在连不上 Exa，验证不了这把密钥，先保存了；下面会显示连没连上。'
    for candidate in [body, *(line[5:].strip() for line in body.splitlines() if line.startswith('data:'))]:
        try:
            reply = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(reply, dict):
            break
    else:
        return 'Exa 的回复看不懂，验证不了这把密钥，先保存了。'
    result = reply.get('result')
    text = next((item.get('text') for item in (result or {}).get('content') or [] if isinstance(item, dict)), '') if isinstance(result, dict) else ''
    if isinstance(result, dict) and result.get('isError'):
        first = text.splitlines()[0][:200] if text else ''
        if re.search(r'[Ii]nvalid (API )?key', text):
            raise errors.Invalid('Exa 拒绝了这个 API Key（Invalid API key），请核对后重新填写。')
        if re.search(r'\b(401|403)\b', text):
            raise errors.Invalid('Exa 拒绝了这个 API Key：' + (first or '请核对后重新填写。'))
        return f'Exa 没有完成验证搜索（{first}），先保存了这把密钥；搜索报错时再来更换。'
    if not isinstance(result, dict):
        error = reply.get('error')
        reason = error.get('message') if isinstance(error, dict) and isinstance(error.get('message'), str) else ''
        raise errors.Invalid('Exa 没有完成验证搜索：' + (reason[:200] or '请核对 API Key。'))
    return None


def _overview():
    """页面的全部起始数据，也是每次保存之后的返回值：{default, proxy, login, problem, pending, channels, services, web}。
    - default：配置里的默认模型；proxy：这台机器有没有可用的代理；login：服务此刻是不是登录模式；
    - problem：助手服务起不来时的原因（例：默认模型所在的通道缺凭据）。这时清单是空的，
      但自定义接口那一路用不到服务，页面仍能保存；
    - pending：从 Studio 这边发起、还没有结果的登录尝试；web：联网检索的状态（见 _web）。
    """
    config = _config()
    default = _default(config)
    try:
        integrations, models, problem, state = _integrations(), _models(), '', _web_status()
    except errors.StudioError as exc:
        integrations, models, problem, state = [], [], str(exc), None
    return {
        'default': config.get('model') if isinstance(config.get('model'), str) else None,
        'proxy': bool(process.proxy()), 'login': process.SERVER.login, 'problem': problem,
        'pending': [{'integration': item['integration'], 'attempt': attempt, 'url': item['url'], 'instructions': item['instructions'],
                     'paste': item['paste']} for attempt, item in _attempts.items()],
        'channels': _channels(config, integrations, models, default),
        'services': _services(integrations, config),
        'web': _web(config, state),
    }


def _answers(fields, answer):
    """按服务给的表单核对页面填的字段，返回交给服务的 answer（{字段名: 值}）。
    - 必填的字段是空的、选了不在选项里的值：抛 Invalid（422）；
    - 这会儿不该填的字段（when 的条件不成立，例：没选企业版就不用填企业地址）：丢掉；
    - 藏起来的字段：用表单给的默认值。
    """
    values = {key: value.strip() for key, value in answer.items()}
    result = {}
    for field in fields:
        name = field.get('key')
        if field.get('hidden'):
            if field.get('default') is not None:
                result[name] = field['default']
            continue
        if not all(values.get(term.get('key')) == term.get('value') for term in field.get('when') or [] if isinstance(term, dict)):
            continue
        value = values.get(name) or (field['default'] if isinstance(field.get('default'), str) else '')
        title = field.get('title') or name
        if field.get('required') and not value:
            raise errors.Invalid('请填写「' + title + '」。')
        if field.get('options') and value not in {option.get('value') for option in field['options'] if isinstance(option, dict)}:
            raise errors.Invalid('「' + title + '」要在给出的选项里选。')
        result[name] = value
    return result


def _variable(name):
    """一个服务的 API Key 在 .env 里的变量名：ADAM_<名字大写>_API_KEY，名字里不能放进变量名的字符换成下划线。例：office → ADAM_OFFICE_API_KEY。"""
    return 'ADAM_' + re.sub(r'[^A-Za-z0-9]', '_', name).upper() + '_API_KEY'


def _environment(name, value):
    """把一个变量写进项目根的 .env（value 是 None 时删掉它），同时改 Studio 进程的环境；其余的行原样保留。
    例：.env 原来是两行 A='1' 和 ADAM_OFFICE_API_KEY='old'，调用 _environment('ADAM_OFFICE_API_KEY', 'new') 之后是 A='1' 和 ADAM_OFFICE_API_KEY='new'。
    文件不存在时新建，权限只有本人可读写。先写临时文件再替换，读到的要么是旧的整份、要么是新的整份。
    """
    path = project.ROOT / '.env'
    text = path.read_bytes().decode('utf-8', 'surrogateescape') if path.exists() else ''
    line = re.compile(r'^(?:export[ \t]+)?' + re.escape(name) + '[ \t]*=', re.M)
    kept = [row for row in text.splitlines(keepends=True) if not line.match(row)]
    if kept and not kept[-1].endswith('\n'):
        kept[-1] += '\n'
    if value is not None:
        kept.append(f"{name}='{value}'\n")
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_bytes(''.join(kept).encode('utf-8', 'surrogateescape'))
    os.chmod(temporary, path.stat().st_mode & 0o777 if path.exists() else 0o600)
    os.replace(temporary, path)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


def _base_url(value):
    """核对页面填的 Base URL：http 或 https，形如 https://<主机>/v1；去掉末尾的斜杠。不合要求时抛 Invalid。"""
    value = value.strip()
    try:
        parts = urlsplit(value)
    except ValueError:
        raise errors.Invalid('Base URL 要以 http:// 或 https:// 开头，形如 https://<主机>/v1。') from None
    if (parts.scheme not in ('http', 'https') or not parts.netloc or parts.query or parts.fragment or parts.username or parts.password
            or any(character.isspace() for character in value)):
        raise errors.Invalid('Base URL 要以 http:// 或 https:// 开头，形如 https://<主机>/v1；不带查询串，也不把密钥写进地址。')
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip('/'), '', ''))


def _stored(config, channel):
    """一个保存过的通道的 API Key（从 Studio 进程的环境里取）；通道不存在、没存过密钥或是别的东西时是空串。"""
    entry = config['provider'].get(channel)
    options = entry.get('options') if isinstance(entry, dict) else None
    references = process.REFERENCE.findall(options.get('apiKey', '')) if isinstance(options, dict) and isinstance(options.get('apiKey'), str) else []
    return os.environ.get(references[0], '') if references else ''


def _refused(code):
    """接口回了错误状态码时给用户看的一句话。不带回接口的回复内容：有的接口会在错误信息里写出收到的密钥。"""
    if code in (401, 403):
        return f'接口拒绝了这次请求（HTTP {code}）：多半是 API Key 不对，或者这个地址不允许从这台机器访问。'
    if code == 404:
        return '这个地址下没有模型清单（HTTP 404）。Base URL 通常要以 /v1 结尾，例如 https://<主机>/v1。'
    if code == 429:
        return '接口限流了（HTTP 429），稍等一会儿再试。'
    return f'接口没有给出模型清单（HTTP {code}）。'


def _endpoint(base, key, through):
    """请求 <Base URL>/models，返回接口给出的模型（[{id, name, owner}]，按模型名排序）和是否因为太多而截断。
    不带 Authorization 头的请求也发得出去：有的本地接口不要密钥。
    """
    local = urlsplit(base).hostname in ('127.0.0.1', 'localhost', '::1')
    if local:
        # 目标就在这台机器上：不经代理，代理多半到不了这里。
        through = ''
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': through, 'https': through} if through else {}))
    request = urllib.request.Request(base + '/models', headers={'Accept': 'application/json', **({'Authorization': 'Bearer ' + key} if key else {})})
    try:
        with opener.open(request, timeout=PROBE_SECONDS) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise errors.Invalid(_refused(exc.code)) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        hint = '。可以试试勾选"经代理"' if not through and not local and process.proxy() else ''
        raise errors.BadReply(f'连不上这个地址，或者它没有在 {PROBE_SECONDS} 秒内给出模型清单。请检查地址和网络{hint}。') from None
    rows = payload.get('data') if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise errors.BadReply('这个地址给出的不是模型清单：要有 data 列表，或者直接是一个列表。')
    models = []
    for row in rows:
        identifier = row.get('id') if isinstance(row, dict) else row
        if isinstance(identifier, str) and identifier.strip():
            shown = next((row[name] for name in ('name', 'display_name') if isinstance(row.get(name), str)), '')
            models.append({'id': identifier, 'name': shown or identifier, 'owner': row['owned_by'] if isinstance(row.get('owned_by'), str) else ''})
    models.sort(key=lambda model: (model['id'].lower(), model['id']))
    return models[:MODEL_LIMIT], len(models) > MODEL_LIMIT


def _limits(context, output):
    """页面填的上下文窗口和最大输出（tokens 数）：填 0 的换成默认值。太小、或者窗口不比最大输出大时抛 Invalid。"""
    context, output = context or DEFAULT_CONTEXT, output or DEFAULT_OUTPUT
    if min(context, output) < LEAST:
        raise errors.Invalid(f'上下文窗口和最大输出至少是 {LEAST}（tokens 数），不想填就留空。')
    if context <= output:
        raise errors.Invalid('上下文窗口要比最大输出大。')
    return context, output


def _key(models, identifier):
    """模型在配置里的键：由它在接口那里的名字改写而来（见 KEY）。
    同一条通道里改写后和已有的键重名、而那一项声明的不是同一个模型时，在后面加序号。
    例：identifier 是 "vendor/alpha-1" 时是 "vendor-alpha-1"；这个键已经被别的模型占着时是 "vendor-alpha-1-2"。
    """
    base = KEY.sub('-', identifier)
    key, serial = base, 1
    while isinstance(models.get(key), dict) and models[key].get('id') not in (None, identifier):
        serial += 1
        key = f'{base}-{serial}'
    return key


def _proxy_flag(wanted):
    """页面勾了"经代理"而这台机器没有代理时抛 Invalid；返回代理地址（没勾时是空串）。"""
    through = process.proxy() if wanted else ''
    if wanted and not through:
        raise errors.Invalid('这台机器没有可用的代理，不能勾选"经代理"。')
    return through


@router.get('')
def overview():
    """页面的全部起始数据（见 _overview）。"""
    return _overview()


@router.post('/probe')
def probe(body: Probe):
    """拉取一个 OpenAI 兼容接口的模型清单（见 _endpoint）；响应是 {endpoint, count, truncated, models}。
    密钥只从服务器发出去，不回给浏览器；接口的回复内容也不带回，只有一句说明原因的话。
    """
    base = _base_url(body.base_url)
    key = body.api_key.strip() or _stored(_config(), body.channel)
    if key and not SECRET.fullmatch(key):
        raise errors.Invalid('API Key 里不能有空白或单引号，最长 512 个字符。')
    models, truncated = _endpoint(base, key, _proxy_flag(body.proxy))
    return {'endpoint': base, 'count': len(models), 'truncated': truncated, 'models': models}


@router.post('/custom')
def custom(body: Custom):
    """保存一个自定义接口，把选中的模型声明在它的通道里，并让服务按新配置重启（有对话在执行时拒绝，409）。
    同名的通道已经存在时在它上面改：接口地址换成新的，模型加进它的声明里，其余的模型声明和别的项不动。
    协议按整条通道生效：助手服务按通道选包，同一条通道里的模型走同一种接口。
    密钥：填了就存进 .env；没填而这条通道之前存过，沿用之前的（页面不用让用户重填）；都没有就不写 apiKey（有的本地接口不要密钥）。
    use 为真时它成为默认模型，并记为用户上次的选择。
    """
    name = body.name.strip()
    if not IDENTIFIER.fullmatch(name):
        raise errors.Invalid('名字要是 1 到 64 个字母、数字、点、下划线或短横线，并以字母或数字开头。')
    base = _base_url(body.base_url)
    identifier = body.model.strip()
    if not MODEL.fullmatch(identifier):
        raise errors.Invalid('模型名是接口认它的名字：1 到 200 个字符，不带空白和 #。')
    context, output = _limits(body.context, body.output)
    through = _proxy_flag(body.proxy)
    if body.protocol not in PACKAGES:
        raise errors.Invalid('接口协议只能是 chat（Chat Completions）或 responses（Responses API）。')
    config = _config()
    settings.check_idle()
    old = config['provider'].get(name)
    old = dict(old) if isinstance(old, dict) else {}
    if old and not old.get('npm'):
        raise errors.Invalid('配置里已经有一个叫 ' + name + ' 的内置服务，换一个名字。')
    options = dict(old.get('options')) if isinstance(old.get('options'), dict) else {}
    references = process.REFERENCE.findall(options['apiKey']) if isinstance(options.get('apiKey'), str) else []
    # 这条通道之前存过密钥、现在还取得到：页面没填密钥时沿用它的引用。
    kept = bool(references) and all(os.environ.get(reference) for reference in references)
    secret, variable = body.api_key.strip(), _variable(name)
    if secret:
        if not SECRET.fullmatch(secret):
            raise errors.Invalid('API Key 里不能有空白或单引号，最长 512 个字符。')
        options['apiKey'] = '{env:' + variable + '}'
    elif not kept:
        # 没填密钥，之前的密钥也用不上：不写引用，免得服务启动时因为缺这个环境变量起不来。
        options.pop('apiKey', None)
    options['baseURL'] = base
    # 经代理的通道：配置里标上 proxy，服务启动前由 channels.prepare() 起转发入口（见 opencode/channels.py）。
    if body.proxy:
        options['proxy'] = True
    else:
        options.pop('proxy', None)
    models = dict(old.get('models')) if isinstance(old.get('models'), dict) else {}
    key = _key(models, identifier)
    models[key] = {'id': identifier, 'name': identifier, 'tool_call': True, 'limit': {'context': context, 'output': output}}
    config['provider'][name] = {**old, 'npm': PACKAGES[body.protocol], 'name': body.label.strip() or old.get('name') or name,
                                'options': options, 'models': models}
    if name not in _enabled(config):
        config['enabled_providers'].append(name)
    model = name + '/' + key
    if body.use:
        config['model'] = model
    if secret:
        # 先把密钥放进 .env 和进程环境，再写配置、重启服务：服务启动时就要取到它。
        _environment(variable, secret)
    settings.store(config)
    if body.use:
        settings.remember({'providerID': name, 'id': key})
    return {'channel': name, 'model': {'providerID': name, 'id': key}, 'default': config.get('model'), 'has_key': 'apiKey' in options,
            'through_proxy': body.proxy, 'protocol': body.protocol}


@router.post('/key')
def key(body: Key):
    """用一个 API Key 连接一个内置服务：密钥写进 .env，配置里写引用（以及表单里别的字段），服务写进 enabled_providers，然后按新配置重启。
    响应是这个服务此刻可用的模型（服务重启之后才列得出，所以要等几秒）。
    抛错：
    - Invalid（422）：密钥的写法不行，或者表单里必填的字段是空的；
    - Conflict（409）：有对话正在执行或等待确认。这时重启服务会打断它，所以什么都不写。
    """
    secret = body.key.strip()
    if not SECRET.fullmatch(secret):
        raise errors.Invalid('API Key 里不能有空白或单引号，最长 512 个字符。')
    integration = _integration(body.integration)
    answers = _answers(_method(integration, 'key').get('form') or [], body.answer)
    config = _config()
    settings.check_idle()
    name = integration['id']
    entry = config['provider'].get(name)
    entry = dict(entry) if isinstance(entry, dict) else {}
    if entry.get('npm'):
        raise errors.Invalid('配置里已经有一条同名的自定义通道：' + name + '。')
    options = dict(entry.get('options')) if isinstance(entry.get('options'), dict) else {}
    # 表单里除密钥外的字段（例：资源名、账号）按字段名写进通道的 options，服务按它自己的声明去读。
    options.update(answers)
    options['apiKey'] = '{env:' + _variable(name) + '}'
    entry['options'] = options
    config['provider'][name] = entry
    if name not in _enabled(config):
        config['enabled_providers'].append(name)
    # 先把密钥放进 .env 和进程环境，再写配置、重启服务：服务启动时就要取到它。
    _environment(_variable(name), secret)
    settings.store(config)
    return {'channel': name, 'models': _models(name)}


@router.get('/models')
def models(provider: str):
    """一个服务此刻可用的模型（见 _models）：{provider, models}。服务没有启用时是 404。"""
    if provider not in _enabled(_config()):
        raise errors.NotFound('这个服务没有启用。')
    return {'provider': provider, 'models': _models(provider)}


@router.post('/select')
def select(body: Select):
    """选好一个模型：写进配置的 model，并记为用户上次的选择，新开的对话立即用它（不用重启服务）。
    模型要在这个服务此刻给出的清单里；写了档位时档位也要在清单里。
    """
    provider, name, variant = body.provider, body.model, body.variant.strip()
    if provider not in _enabled(_config()):
        raise errors.NotFound('这个服务没有启用。')
    offered = {model['id']: model for model in _models(provider)}
    if name not in offered:
        raise errors.Invalid('这个服务现在没有提供这个模型，刷新模型清单后再选。')
    if variant and variant not in offered[name]['variants']:
        raise errors.Invalid('这个模型没有这一档推理强度。')
    reference = {'providerID': provider, 'id': name, **({'variant': variant} if variant else {})}
    config = _config()
    config['model'] = provider + '/' + name + ('#' + variant if variant else '')
    settings.write(config)
    settings.remember(reference)
    return {'model': reference, 'default': config['model']}


def _state(integration, attempt):
    """问服务一次登录尝试的状态；服务里已经没有这次尝试时返回 None。"""
    status, reply = process.SERVER.request('GET', f'/api/integration/{integration}/connect/oauth/{attempt}', timeout=30)
    if status == 404:
        return None
    data = reply.get('data') if isinstance(reply, dict) and 'data' in reply else reply
    if status >= 400 or not isinstance(data, dict):
        raise errors.BadReply('助手服务没有给出这次登录的状态。')
    return data


def _settled(integration, attempt, state):
    """一次登录尝试有了结果（state 是服务给的状态，或者一句说明）：忘掉它，让服务回到普通模式，登录成功时带上这个服务此刻可用的模型。
    登录没有成功、而这个服务是这次发起时才写进 enabled_providers 的：把它从清单里撤掉，不留一个没有凭据的服务在那里。
    """
    added = _attempts.get(attempt, {}).get('added')
    _attempts.pop(attempt, None)
    if added and state.get('status') not in ('complete', 'connected'):
        try:
            config = _config()
            if _default(config) != integration and integration in _enabled(config):
                config['enabled_providers'] = [item for item in _enabled(config) if item != integration]
                settings.write(config)
        except errors.StudioError:
            pass
    process.SERVER.resume()
    result = {'status': state.get('status') or 'cancelled', 'message': state.get('message') or ''}
    if result['status'] in ('complete', 'connected'):
        result['models'] = _models(integration)
    while len(_results) >= KEPT:
        _results.pop(next(iter(_results)))
    _results[attempt] = {'integration': integration, 'outcome': result}
    return result


def _watch_later(integration, attempt):
    """起后台线程盯一次登录尝试（见 _watch）。"""
    threading.Thread(target=_watch, args=(integration, attempt), name='studio-login', daemon=True).start()


def _watch(integration, attempt):
    """后台盯着一次登录尝试，直到它有了结果：每两秒问服务一次，结束后收尾（见 _settled）。
    页面自己也在轮询，但页面可能被关掉：收尾不能只靠它，否则助手服务会一直按登录模式运行到窗口过期。
    页面和这里谁先看到结果都行：_settled 做两遍是安全的，结果也留给晚到的一方（见 _results）。
    """
    deadline = time.time() + WATCH
    while attempt in _attempts and time.time() < deadline:
        time.sleep(2)
        if attempt not in _attempts:
            return
        try:
            state = _state(integration, attempt)
        except errors.StudioError:
            continue
        if state is not None and state.get('status') != 'pending':
            _settled(integration, attempt, state)
            return


def _status(integration, attempt):
    """一次登录尝试的状态：{status, message, models?}。status 是 pending，或者终态（complete 是登录成功，failed、expired、cancelled 是没有连上）。"""
    if _attempts.get(attempt, {}).get('integration') != integration:
        # 已经结束了（多半是后台先看到了结果）：把留着的那个结果给它。
        result = _results.get(attempt, {})
        if result.get('integration') == integration:
            return result['outcome']
        raise errors.NotFound('这次登录已经结束，或者不是从这里发起的。')
    state = _state(integration, attempt)
    if state is None:
        # 服务里已经没有这次尝试：多半是后台刚收完尾（见 _watch），结果还留着；真没有了就是服务重启过，这次尝试随之失效。
        result = _results.get(attempt, {})
        if result.get('integration') == integration:
            return result['outcome']
        return _settled(integration, attempt, {'status': 'cancelled', 'message': '这次登录已经失效，请重新发起。'})
    if state.get('status') != 'pending':
        return _settled(integration, attempt, state)
    return {'status': 'pending'}


@router.post('/oauth/start')
def start(body: Login):
    """发起一次登录授权；响应是 {attempt, url, instructions, mode, paste, proxy}。
    url 是要用户在浏览器里打开的授权地址；paste 为真时，登录完成后要把浏览器地址栏里的完整地址交给 /oauth/complete。
    步骤：
    1. 把这个服务写进 enabled_providers（没写过时），让服务按新配置停掉；
    2. 按登录模式把服务拉起来：它带着 Studio 的代理，因为授权服务器多半要经代理才连得通；
    3. 请服务发起授权，记下尝试编号。
    有对话在执行或等待确认时拒绝（409）：重启服务会打断它。
    """
    integration = _integration(body.integration)
    answers = _answers(_method(integration, 'oauth', body.method).get('form') or [], body.answer)
    settings.check_idle()
    config = _config()
    # 这次发起才把服务写进启用清单的，记下来：登录没有成功时要把它撤掉（见 _settled）。
    added = integration['id'] not in _enabled(config)
    if added:
        config['enabled_providers'].append(integration['id'])
        settings.store(config)
    else:
        process.SERVER.stop()
    try:
        process.SERVER.ensure(with_proxy=True)
        begun = _service('POST', f"/api/integration/{integration['id']}/connect/oauth", {'methodID': body.method, 'answer': answers})
    except Exception:
        process.SERVER.resume()
        raise
    attempt = str(begun.get('attemptID') or '') if isinstance(begun, dict) else ''
    if not attempt:
        process.SERVER.resume()
        raise errors.BadReply('助手服务没有发起这次登录。')
    item = _attempts[attempt] = {'integration': integration['id'], 'url': str(begun.get('url') or ''), 'instructions': str(begun.get('instructions') or ''),
                                 'paste': begun.get('paste') is True, 'added': added}
    _watch_later(integration['id'], attempt)
    return {key: item[key] for key in ('integration', 'url', 'instructions', 'paste')} | {'attempt': attempt, 'mode': begun.get('mode') or 'auto',
                                                                                       'proxy': bool(process.proxy())}


@router.get('/oauth/status')
def oauth_status(integration: str, attempt: str):
    """一次登录尝试的状态（见 _status）。"""
    return _status(integration, attempt)


@router.post('/oauth/complete')
def complete(body: Paste):
    """把登录完成后浏览器地址栏里的完整地址交给服务（start 的响应里 paste 为真时才要这样做），然后返回这次尝试的状态。"""
    if not body.code.strip():
        raise errors.Invalid('请粘贴登录完成后浏览器地址栏里的完整地址。')
    _service('POST', f"/api/integration/{body.integration}/connect/oauth/{body.attempt}/complete", {'code': body.code.strip()})
    return _status(body.integration, body.attempt)


@router.post('/oauth/cancel')
def cancel(body: Attempt):
    """放弃一次登录尝试：告诉服务结束它，让服务回到普通模式。"""
    if _attempts.get(body.attempt, {}).get('integration') == body.integration:
        try:
            _service('DELETE', f"/api/integration/{body.integration}/connect/oauth/{body.attempt}")
        except errors.StudioError:
            pass
        return _settled(body.integration, body.attempt, {'status': 'cancelled'})
    process.SERVER.resume()
    return {'status': 'cancelled'}


@router.post('/remove')
def remove(body: Remove):
    """移除一个服务：从 enabled_providers 和 provider 里去掉它，删掉助手服务里它的凭据（登录授权的令牌）和 .env 里不再被引用的密钥。
    它是默认模型所在的服务时，默认模型换成别的服务里的第一个模型；没有别的可用模型时拒绝（Adam 不能没有模型）。
    响应是页面的全部起始数据（见 _overview）。
    """
    config = _config()
    name = body.provider
    if name not in _enabled(config):
        raise errors.NotFound('这个服务没有连接。')
    settings.check_idle()
    rest = [model for model in _models() if model['provider'] != name]
    default = _default(config)
    if default == name and not rest:
        raise errors.Invalid('这是 Adam 现在唯一的模型来源：先连接别的服务、选好模型，再来移除它。')
    # 先删服务里的凭据：服务还在运行的时候删。
    for credential in _service('GET', '/api/credential') or []:
        if isinstance(credential, dict) and credential.get('integrationID') == name:
            _service('DELETE', f"/api/credential/{credential['id']}")
    config['enabled_providers'] = [item for item in _enabled(config) if item != name]
    entry = config['provider'].pop(name, None)
    if default == name:
        config['model'] = rest[0]['provider'] + '/' + rest[0]['id']
    settings.store(config)
    for reference in process.REFERENCE.findall(json.dumps(entry if isinstance(entry, dict) else {})):
        if reference not in process.references(config):
            _environment(reference, None)
    return _overview()


@router.post('/web')
def web(body: Web):
    """开启或关闭联网检索，让助手服务按新配置重启（有对话在执行或等待确认时拒绝，409）。响应是 {web, check}：web 见 _web；
    check 是一句说明或者没有（None），只在这次填了密钥、而它没能验证成功时才有（见 _check_web）。
    开启：填了密钥就先向 Exa 验证它（不对时抛 Invalid，422，什么都不写），再存进 .env 和 Studio 进程的环境；
    没填而之前保存过就沿用，.env 里还没有值时（密钥来自启动 Studio 的环境）顺手存进去，这样之后从别的终端重启 Studio 也还有它。
    两处都没有密钥时抛 Invalid（422），什么都不写。
    关闭：只把联网服务从配置里拿掉，密钥留着，下次开启不用再填；本来就是关闭的时不写配置、不重启服务。
    服务的声明（process.WEB）每次开启都原样重写：配置里这一项被手改过也按产品定的来。
    """
    config = _config()
    settings.check_idle()
    variable = process.WEB_VARIABLE
    check = None
    if body.enabled:
        secret = body.api_key.strip()
        if secret:
            if not SECRET.fullmatch(secret):
                raise errors.Invalid('API Key 里不能有空白或单引号，最长 512 个字符。')
            check = _check_web(secret)
        elif not os.environ.get(variable):
            raise errors.Invalid('请填写 Exa 的 API Key。')
        if secret:
            _environment(variable, secret)
        elif not _in_file(variable):
            _environment(variable, os.environ[variable])
        mcp = config['mcp'] if isinstance(config.get('mcp'), dict) else {}
        servers = mcp['servers'] if isinstance(mcp.get('servers'), dict) else {}
        mcp['servers'], config['mcp'] = servers, mcp
        servers[process.WEB_NAME] = json.loads(json.dumps(process.WEB))
    elif process.web(config) is not None:
        del config['mcp']['servers'][process.WEB_NAME]
        if not config['mcp']['servers']:
            del config['mcp']['servers']
        if not config['mcp']:
            del config['mcp']
    else:
        return {'web': _web(config), 'check': None}
    settings.store(config)
    return {'web': _web(config), 'check': check}
