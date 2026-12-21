"""Studio 托管的 OpenCode 服务：一个 `opencode serve` 子进程，随 Studio 启动、被看护、随 Studio 退出。

对话、流式输出、停止、回退、权限确认、子代理都是这个服务自己的能力，Studio 不重新实现：
  浏览器经 opencode/proxy.py 转发调用它，题面解读经 opencode/client.py 向它提问。

启动时交给服务的东西：
- 配置（OPENCODE_CONFIG_CONTENT）：env_studio/opencode.json 的内容原样交给服务。这个文件就是助手模型通道的完整声明——
  provider、接口地址、模型、推理档位和默认模型；凭据不写在里面，写成 {env:变量名}，由服务从自己的环境变量展开；
- 配置里引用到的环境变量：只把 {env:变量名} 点到的那几个从 Studio 进程的环境里取出来交给服务（model_env），其余环境变量不继承；
- 代理（STUDIO_PROXY）：Studio 启动环境里的 HTTPS_PROXY（大小写都认），助手探测网络线路、走代理下载时用它；没有设置时是空字符串。
  只交给助手按需使用，不叫 HTTPS_PROXY：那样服务自己的请求（模型接口）也会走代理；
- 项目级扩展：服务的工作目录是项目根，所以项目根 .opencode/ 下的 agents（studio、preview）和 plugins（studio.ts）会被加载；
- 访问凭据（OPENCODE_SERVER_PASSWORD）：每次启动随机生成，只放在服务进程的环境变量里，proxy.py 和 client.py 用它拼 Basic 认证头；
- 内部接口（STUDIO_TOOL_URL、STUDIO_TOOL_TOKEN）：tools.py 启动的小接口的地址和凭据（main.py 启动它后记在 Host.tools 上），
  插件里的 adam_* 工具靠它们回调 Studio；
- 隔离的 HOME：<项目根>/cache/env-studio/opencode/home，服务的会话库、日志和快照都在这里，不读也不写服务器账户自己的配置。
- 经代理的通道（opencode/channels.py）：配置里声明了 "proxy": true 的模型通道直连不通、要经上面那个代理，
  Studio 在本机起一个转发入口，把它的接口地址换成入口的地址；服务的请求照常发出，由入口经代理转过去。
- 登录模式（/connect 的登录授权期间，见 opencode/connect.py）：服务临时带着上面那个代理启动，登录结束就改回不带代理；
- 联网检索（配置的 mcp.servers 里登记的 exa 服务，见 WEB）：密钥和模型的凭据一样是 {env:变量名} 引用、经 model_env() 传递，由 /connect 的"联网检索"开关。

例：Studio 启动后 cache/env-studio/opencode/ 长这样
    home/          服务的 HOME（.local/share/opencode/ 下是会话库和日志）
    tmp/           服务的临时目录
    server.log     服务的标准输出和标准错误，启动失败时看这里

模型的凭据只从 Studio 进程的环境读取，经子进程的环境变量传递，不进配置内容、日志和响应。
"""
import base64
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

from harnesses.opencode import profile as opencode

from ..platform import errors, project
from . import channels

#: 服务自己的目录：<项目根>/cache/env-studio/opencode/。
CACHE = project.CACHE / 'opencode'
# 就绪的标志：这两个项目级 agent 和这个项目级插件都已加载。服务刚监听端口时它们还没加载完，这时发请求会找不到 agent。
AGENTS = ('studio', 'preview')
PLUGIN = 'studio'
# 启动后最多等这么久（秒）。
STARTUP = 60
# 登录模式最多持续这么久（秒）：授权尝试本身十分钟就过期，这里再多留几分钟给换令牌。
LOGIN = 15 * 60
# 登录模式下不走代理的地址：转发入口和内部接口都在回环地址上。
LOOPBACK = '127.0.0.1,localhost,::1'
#: 服务的配置文件，相对项目根。它就是助手模型通道的声明，字段含义见 env_studio/backend/AGENTS.md。
CONFIG = 'env_studio/opencode.json'
#: 配置里对环境变量的引用。服务展开它时从自己的环境变量里取值，这些变量由 model_env() 从 Studio 的环境里挑出来交给它。
REFERENCE = re.compile(r'\{env:([A-Za-z_][A-Za-z0-9_]*)\}')
#: 联网检索：助手服务通过这个 MCP 服务拿到搜索和读网页两个工具。它是配置里 mcp.servers 的一项，由 /connect 的"联网检索"写进去（见 opencode/connect.py），
#: 不让用户或助手手写：studio_doctor.py 也按它判断联网检索开没开。
#: 网址上的 tools 只开这两个：服务还提供别的工具（例：替用户自主完成搜索的 agent），用不到的不带进来。
#: oauth 为假，密钥放在请求头里，配置里只写引用；codemode 为假，两个工具以 exa_web_search_exa、exa_web_fetch_exa 的名字直接出现在工具清单里，
#: 和 .opencode/agents/studio.md 里 exa_* 的确认规则、前端确认卡上的中文名对得上。
WEB = {'type': 'remote', 'url': 'https://mcp.exa.ai/mcp?tools=web_search_exa,web_fetch_exa', 'oauth': False,
       'headers': {'x-api-key': '{env:EXA_API_KEY}'}, 'codemode': False}
#: 联网服务在配置 mcp.servers 里的名字；它的密钥在 .env 里的变量名（.env.example 里已有这一项）。
WEB_NAME, WEB_VARIABLE = 'exa', 'EXA_API_KEY'


def read():
    """读配置文件并解析成 JSON 对象。读不出、不是 JSON、或者不是对象时抛 ModelUnavailable（503）。"""
    try:
        config = json.loads((project.ROOT / CONFIG).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise errors.ModelUnavailable('请检查 ' + CONFIG + '。') from None
    if not isinstance(config, dict):
        raise errors.ModelUnavailable('请检查 ' + CONFIG + '。')
    return config


def _default_in(config):
    """把配置里的默认模型（model）换成服务里的引用。

    例：model 是 "baseline/solver#high" 时返回 {'providerID': 'baseline', 'id': 'solver', 'variant': 'high'}；没写档位时没有 variant 这一项。
    模型分两种：
    - 在配置里声明的（provider.<名字>.models.<模型>）：这一项带着 variants 时，写的档位必须是其中之一；
    - 没在配置里声明的：只有服务内置的服务可以这样（见 declares），模型和档位由服务自己的清单给出，这里只要求这个服务写在 enabled_providers 里。
    抛 ModelUnavailable（503）的情形：没有 model、不是 <provider>/<模型> 的形式、要自己声明模型的通道里没有这个模型、它的服务没有启用，
      或者模型声明了档位却不是其中之一。
    """
    try:
        provider, _, rest = config['model'].partition('/')
        name, _, variant = rest.partition('#')
        if not provider or not name:
            raise ValueError
        entry = config['provider'].get(provider)
        declared = entry.get('models', {}).get(name) if isinstance(entry, dict) else None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise errors.ModelUnavailable('请检查 ' + CONFIG + ' 里的默认模型（model）。') from None
    if not isinstance(declared, dict):
        # 配置里没有这个模型的声明：通道要自己声明模型时不合法；否则它是服务内置的服务，只要求这个服务启用着。
        if declares(config, provider):
            raise errors.ModelUnavailable(CONFIG + ' 里的默认模型没有在它的通道下声明，请检查 provider 里的模型。')
        if provider not in (config.get('enabled_providers') or []):
            raise errors.ModelUnavailable(CONFIG + ' 里的默认模型所在的服务没有启用，请检查 enabled_providers。')
    variants = declared.get('variants') if isinstance(declared, dict) and 'variants' in declared else None
    if variant and isinstance(variants, dict) and variant not in variants:
        raise errors.ModelUnavailable('默认模型的推理档位没有在 ' + CONFIG + ' 里声明，请检查配置。')
    return {'providerID': provider, 'id': name, **({'variant': variant} if variant else {})}


def declares(config, provider):
    """一个通道的模型是不是要在配置里逐个声明：通道里写了 npm 包或接口地址（options.baseURL）时要，否则不要。

    写了 npm 包或接口地址的通道接的是自定义的接口，服务不知道它有哪些模型，要用的每个模型都写进 provider.<名字>.models；
    两者都没写的是服务内置的服务（/connect 连上的，见 opencode/connect.py），模型清单随服务本身来，
      配置里至多补个别模型的声明（例：上下文窗口）。
    例：provider 是 {"office": {"npm": "@ai-sdk/openai-compatible", "options": {"baseURL": "http://<地址>/v1"}, "models": {…}}} 时 declares(config, "office") 为真；
      provider 是 {"acme": {"options": {"apiKey": "{env:ACME_KEY}"}}} 或没有 acme 这一项时 declares(config, "acme") 为假。
    """
    entry = config.get('provider')
    entry = entry.get(provider) if isinstance(entry, dict) else None
    if not isinstance(entry, dict):
        return False
    options = entry.get('options')
    return bool(entry.get('npm')) or (isinstance(options, dict) and bool(options.get('baseURL')))


def configuration():
    """读出服务的整份配置，就是 env_studio/opencode.json 的内容；返回之前检查它的骨架。

    这个文件是助手模型通道的唯一声明：
    - enabled_providers：启用的 provider；/connect 连上的内置服务也记在这里，它们的模型来自服务自己的清单，不在配置里逐个声明；
    - provider.<名字>.options：接口地址（baseURL）和凭据（apiKey），凭据写成 {env:变量名}，值在项目的 .env 里；
    - provider.<名字>.models.<模型>.variants：可选的推理档位；
    - model：默认模型，形如 <provider>/<模型>#<档位>，新会话不另选时用的就是它；
    - mcp.servers：联网检索登记在这里（见 WEB），由 /connect 的"联网检索"开关，不手写。

    例：文件里 enabled_providers 是 ["baseline"]、provider.baseline.models.solver 声明了 low、high 两档、model 是 "baseline/solver#high" 时，
      原样返回这份配置；model 写成 "baseline/solver#medium" 时抛 ModelUnavailable，因为没声明这一档。

    抛错：
    - ModelUnavailable（503）：文件读不出、不是 JSON 对象、缺 enabled_providers、provider 或 model，或者默认模型不合法（见 _default_in）。
      消息里只有一句说明，不带读到的配置内容。
    """
    config = read()
    if not isinstance(config.get('provider'), dict) or not isinstance(config.get('enabled_providers'), list) or 'model' not in config:
        raise errors.ModelUnavailable('请检查 ' + CONFIG + '。')
    _default_in(config)
    return config


def default_model():
    """配置里的默认模型在服务里的引用（见 _default_in）。例：{'providerID': 'baseline', 'id': 'solver', 'variant': 'high'}。"""
    return _default_in(read())


def references(config):
    """配置里引用到的环境变量名（{env:变量名}），去重后按字母排序。

    例：provider 的 apiKey 是 "{env:SOME_KEY}" 时返回 ['SOME_KEY']。
    """
    return sorted(set(REFERENCE.findall(json.dumps(config))))


def web(config):
    """配置里登记的联网服务（mcp.servers 里 WEB_NAME 的那一项，见 WEB）；没有登记，或者 mcp、servers、这一项里有不是对象的，都是 None。
    例：配置是 {"mcp": {"servers": {"exa": {…}}}} 时返回 {…}；配置是 {"mcp": {"servers": {}}} 或 {"mcp": "disabled"} 时返回 None。
    """
    mcp = config.get('mcp')
    servers = mcp.get('servers') if isinstance(mcp, dict) else None
    return servers.get(WEB_NAME) if isinstance(servers, dict) and isinstance(servers.get(WEB_NAME), dict) else None


def model_env(config):
    """按配置里的引用，从 Studio 进程的环境里挑出要交给服务的环境变量，返回 {变量名: 值}。

    凭据的值只在这里从进程环境读一次，只放进服务进程的环境，不进配置内容、日志和响应。
    例：配置引用了 SOME_KEY，进程环境里 SOME_KEY 是 'test-only' 时返回 {'SOME_KEY': 'test-only'}。
    有被引用的变量没有设置或是空串时抛 ModelUnavailable（503），消息里只有变量名。
    """
    picked = {name: os.environ.get(name) for name in references(config)}
    if missing := sorted(name for name, value in picked.items() if not value):
        raise errors.ModelUnavailable(CONFIG + ' 引用的环境变量没有设置：' + '、'.join(missing) + '。')
    return picked


def proxy():
    """助手联网可以用的代理地址：Studio 启动环境里的 HTTPS_PROXY（大小写都认），没有时依次看 ALL_PROXY；都没有时是空字符串。

    例：环境里 HTTPS_PROXY 是 'http://proxy.example.invalid:8080' 时返回它；只设置了小写的 https_proxy 时返回小写那个的值。
    它交给服务时叫 STUDIO_PROXY：助手联网前用它测"经代理"这条线路，用户选了代理才用它下载，服务自己的请求不受影响。
    """
    for name in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        if os.environ.get(name):
            return os.environ[name]
    return ''


def model_keys():
    """模型凭据的值：配置引用到的环境变量里，当前有值的那些。client.py 用它们检查模型的回复里有没有带出凭据。

    configuration() 抛 ModelUnavailable（503）时原样抛出。
    """
    return [value for name in references(configuration()) if (value := os.environ.get(name))]


class PluginFailed(Exception):
    """项目级插件加载失败，原因在消息里；只在启动过程的就绪检查里抛。"""


class Host:
    """常驻的 OpenCode 服务。整个 Studio 只有一个实例（下面的 SERVER）。

    用法：
    - ensure()：没启动或进程已经退出就启动一次并等到就绪；proxy、client 在每次请求前调用它，所以服务意外退出后会被自动拉起；
    - request()：向服务发一次请求；
    - auth()：Basic 认证头的值；
    - busy()：有对话在执行或等待确认时为真，重启服务之前先问它（opencode/settings.py 保存自动压缩设置时用）；
- stop()：Studio 退出时结束进程。
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.port = 0
        self.password = ''
        # 内部工具接口的 (端口, 凭据)，由 main.py 在启动时经 tools.serve() 建好后记在这里；服务重启时沿用，不重复启动。
        self.tools = None
        # 经代理通道的转发入口（channels.serve() 的返回值），每次启动服务时重建；没有这样的通道或是直连时是 None。
        self.channel = None
        # 登录模式：/connect 做登录授权期间服务带着代理启动（见 ensure 的 with_proxy）；login_until 是这一段的截止时刻，
        # 过了之后下一次 ensure() 会把服务停掉、改回普通模式。
        self.login = False
        self.login_until = 0.0

    def running(self):
        """服务进程还在运行时为真。"""
        return self.process is not None and self.process.poll() is None

    def busy(self):
        """有对话正在执行、或有等待确认的权限请求时为真；服务没在运行时为假。

        重启服务会打断正在执行的对话、丢掉等待确认的请求，所以要重启之前先问它。
        例：/api/session/active 返回 {"data": {"ses_1": {"type": "running"}}} 时为真；返回 {"data": {}} 且没有待确认的请求时为假。
        """
        if not self.running():
            return False
        active = (self.call('GET', '/api/session/active')[1] or {}).get('data') or {}
        pending = (self.call('GET', '/api/permission/request')[1] or {}).get('data') or []
        return bool(active) or bool(pending)

    def ensure(self, with_proxy=False):
        """服务在运行就直接返回；否则启动一次并等到就绪。

        with_proxy 为真时按登录模式启动：服务带着 Studio 的代理（/connect 的登录授权要由服务自己去连授权服务器，见 opencode/connect.py），
        回环地址不走代理。登录模式下启动的服务在 LOGIN 秒之后、下一次调用 ensure() 而且没有对话在用它时被停掉，改回普通模式。
        抛错：
        - ModelUnavailable（503）：找不到 OpenCode 可执行文件、配置读不出、服务起不来或在 STARTUP 秒内没有就绪，
      以及项目级插件加载失败（这时带上插件写的报错）。
        两个线程同时调用时只有一个真正启动，另一个等它结束后看到服务已在运行。
        """
        with self.lock:
            if self.running():
                # 上一次是登录模式启动的：登录窗口过了、也没有对话在用它，就停掉，下面按普通模式重新启动。
                if self.login and time.time() >= self.login_until and not self.busy():
                    self._release()
                else:
                    return
            CACHE.mkdir(parents=True, exist_ok=True)
            home = CACHE / 'home'
            (home / 'tmp').mkdir(parents=True, exist_ok=True)
            if self.tools is None:
                raise errors.ModelUnavailable('内部工具接口没有启动，请重启 Studio。')
            # 服务自己退出时没人替它收转发入口：先把上一次留下的收掉，再为这次启动建新的。
            self._release()
            # 配置和它引用到的环境变量先取好：任何一样有问题都在启动服务之前报出来。
            config = configuration()
            model = model_env(config)
            # 声明成经代理的通道：起转发入口，把它们的接口地址换成入口的地址。
            # 服务没起来之前就失败时，下面把刚起的入口收掉，不留一个没人用的入口在监听。
            config, self.channel = channels.prepare(config, proxy())
            try:
                binary = opencode.binary()
            except FileNotFoundError:
                self._release()
                raise errors.ModelUnavailable('未找到项目的 OpenCode 运行环境。') from None
            # 先占一个空闲端口再交给服务。服务监听失败会直接退出，下面的就绪检查会看到。
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                self.port = probe.getsockname()[1]
            self.password = secrets.token_urlsafe(24)
            # 不继承 Studio 进程的环境：只交给出下面这一份，PATH 例外——服务里的 shell 工具要用到系统命令。
            env = {
                'HOME': str(home), 'TMPDIR': str(home / 'tmp'), 'LANG': 'C.UTF-8', 'PATH': os.environ.get('PATH') or '/usr/bin:/bin',
                # 配置里的 {env:变量名} 引用到的变量（模型的凭据，地址写成引用时也包括它）。
                **model,
                # 助手联网可以用的代理，用户选了代理才用它下载。
                'STUDIO_PROXY': proxy(),
                'STUDIO_TOOL_URL': f'http://127.0.0.1:{self.tools[0]}', 'STUDIO_TOOL_TOKEN': self.tools[1],
                'OPENCODE_CONFIG_CONTENT': json.dumps(config, ensure_ascii=False),
                'OPENCODE_SERVER_PASSWORD': self.password,
                # 不自动更新、不联网拉取模型列表（模型只有配置里声明的这些）、不加载 OpenCode 自带的第三方插件；项目级扩展要加载，所以不关项目配置。
                'OPENCODE_DISABLE_AUTOUPDATE': 'true', 'OPENCODE_DISABLE_MODELS_FETCH': 'true', 'OPENCODE_DISABLE_DEFAULT_PLUGINS': 'true',
            }
            # 登录模式：服务自己的请求经 Studio 的代理出去，回环地址除外（转发入口和内部接口都在回环地址上）。
            # 这段时间里助手执行的命令也带着代理，所以登录一结束就改回去（resume），窗口过了也会自动改回去（见 ensure 的开头）。
            address = proxy() if with_proxy else ''
            self.login, self.login_until = bool(address), time.time() + LOGIN if address else 0.0
            if address:
                env.update({'HTTPS_PROXY': address, 'https_proxy': address, 'HTTP_PROXY': address, 'http_proxy': address,
                            'NO_PROXY': LOOPBACK, 'no_proxy': LOOPBACK})
            log = open(CACHE / 'server.log', 'ab')
            try:
                self.process = subprocess.Popen(
                    [str(binary), 'serve', '--hostname', '127.0.0.1', '--port', str(self.port)],
                    cwd=project.ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                log.close()
                self._release()
                raise errors.ModelUnavailable('模型服务启动失败，请检查运行环境。') from None
            log.close()
            deadline = time.monotonic() + STARTUP
            while time.monotonic() < deadline and self.running():
                try:
                    if self.ready():
                        return
                except PluginFailed as exc:
                    self._release()
                    raise errors.ModelUnavailable('Studio 插件加载失败：' + str(exc)) from None
                time.sleep(0.5)
            self._release()
            raise errors.ModelUnavailable('模型服务启动失败，请检查 cache/env-studio/opencode/server.log。')

    def auth(self):
        """Basic 认证头的值：用户名固定是 opencode，密码是本次启动随机生成的。"""
        return 'Basic ' + base64.b64encode(f'opencode:{self.password}'.encode()).decode()

    def call(self, method, path, body=None, timeout=10):
        """向服务发一次请求，返回 (状态码, 响应的 JSON；不是 JSON 时是 None)。不检查服务是否在运行。

        连不上服务（进程刚退出、端口还没监听）时抛 ModelUnavailable（503）。
        """
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=data, method=method, headers={
            'Authorization': self.auth(), 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw, status = exc.read(), exc.code
        except (urllib.error.URLError, OSError, ValueError):
            raise errors.ModelUnavailable('模型服务暂不可用，请稍后重试。') from None
        else:
            status = response.status
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    def request(self, method, path, body=None, timeout=10):
        """先 ensure() 再发请求：服务意外退出后，下一次请求会把它重新拉起来。"""
        self.ensure()
        return self.call(method, path, body, timeout)

    def ready(self):
        """两个 agent 和插件都加载完了才算是就绪；插件加载失败时抛 PluginFailed（带上插件写的原因），端口还没监听时返回假。

        项目级的插件有加载失败的就抛，不看它的名字：例：Studio 从另一个检出目录的子目录里启动时，服务会把两个目录的同名插件都加载一遍，
        后加载的那个报 Duplicate plugin ID；只认第一个的话，这次改动其实没有生效，却看不出来。
        """
        for name in AGENTS:
            try:
                if self.call('GET', f'/api/agent/{name}')[0] != 200:
                    return False
            except errors.ModelUnavailable:
                return False
        plugins = (self.call('GET', '/api/plugin')[1] or {}).get('data') or []
        active = False
        for plugin in plugins:
            if plugin.get('source', {}).get('type') != 'local':
                continue
            state = plugin.get('state', {})
            if state.get('status') == 'failed':
                raise PluginFailed(str(state.get('error', '')).splitlines()[0])
            active = active or plugin.get('id') == PLUGIN
        return active

    def stop(self):
        """结束服务进程（见 _stop），然后关掉它用的转发入口：它只替这个服务转发，服务不在了就没有用处。

        和 ensure() 共用 self.lock：两个线程同时一个在停、一个在启动时排成先后。
        不排的话会出这样的事：这里刚把 self.process 置空、还在等旧进程退出，ensure() 已经建好新的转发入口、启动了新服务，
        这里收尾时关掉的就是 self.channel 里那个新入口，新服务拿着一个已经关掉的端口，之后每次请求都连接被拒。
        """
        with self.lock:
            self._release()

    def resume(self):
        """登录授权结束之后调用：服务是登录模式启动的、而且没有对话在用它时，把它停掉，下一次请求再按普通模式启动。

        有对话在用时不停：等登录窗口过了，由 ensure() 的开头在空闲时改回去。
        例：/connect 里的一次登录以 connected、error、expired 或 cancelled 收尾时，连接页调一次这里。
        """
        with self.lock:
            if self.login and not self.busy():
                self._release()

    def _release(self):
        """stop() 的实现：先结束服务进程，再关掉它用的转发入口。调用方必须已经拿着 self.lock（ensure() 启动失败时也在这里收尾）。"""
        self.login, self.login_until = False, 0.0
        try:
            self._stop()
        finally:
            channel, self.channel = self.channel, None
            if channel is not None:
                channel.close()

    def _stop(self):
        """结束服务进程：先发 TERM 让它自己收尾，十秒内不退出再 KILL；连同它派生的子进程一组处理。"""
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                return
            try:
                process.wait(10)
                return
            except subprocess.TimeoutExpired:
                continue


#: 整个 Studio 唯一的那个服务。
SERVER = Host()
