"""要经代理才连得上的模型通道：Studio 在本机替它转发。

有的模型接口放在别的网段，这台机器直连不通，经代理才通（例：内网自建的推理服务）。
助手托管的 OpenCode 服务不带任何代理：它执行的命令要分直连和代理两条线路（见项目根 .opencode/agents/studio.md 的"联网"），
给整个服务挂上代理，助手克隆、装依赖时也就都走代理了。
所以这样的通道由 Studio 代劳：通道在 env_studio/opencode.json 里声明 "proxy": true，Studio 启动服务之前在本机的回环地址上起一个转发入口，
把通道的接口地址换成入口的地址；服务照常请求入口，入口经代理把请求送到真正的地址，回答原样流回去。

例：provider.<名字>.options 在文件里是

    {"baseURL": "http://<接口地址>/v1", "apiKey": "{env:…}", "proxy": true}

交给服务的配置里它变成

    {"baseURL": "http://127.0.0.1:<端口>/<名字>/v1", "apiKey": "{env:…}", "headers": {"X-Studio-Channel": "<凭据>"}}

服务请求 /<名字>/v1/chat/completions 时，转发入口经代理请求 http://<接口地址>/v1/chat/completions。

转发入口只监听回环地址、端口随机，随服务的启动而起、随服务的停止而关（opencode/process.py 调用 serve() 和返回对象上的 close()）。
每个请求都要带 X-Studio-Channel，和启动时生成的凭据对不上、或者路径里的通道名没有登记时返回 403。
代理地址取 process.proxy()；没有代理时通道原样交给服务，由模型接口自己报连不上。

使用者只有 opencode/process.py。
"""
import hmac
import http.client
import json
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

from ..platform import errors

#: 通道名会成为转发入口路径里的第一段，所以只许这些字符。
NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
#: 转发入口上认凭据的请求头。
HEADER = 'X-Studio-Channel'
#: 不带过去的请求头：它们说的是自己这一段连接的事（Host 按上游重写，Content-Length 按读到的请求体重算）。
SKIP = {'host', 'connection', 'content-length', 'transfer-encoding', 'keep-alive', 'te', 'upgrade', 'trailer', 'proxy-connection',
        'proxy-authorization', 'expect', HEADER.lower()}
#: 连上游（经代理时就是连代理）最多等这么久（秒）。连上之后不设读超时：模型想很久才吐出第一个字是常事。
CONNECT = 60
#: 一次从上游读多少字节就写给下游多少：流式回答里的每一小块都要马上送到。
CHUNK = 65536


def split(config):
    """把配置分成两份：交给服务的配置（里面的 proxy 标记已经去掉）和要转发的通道 {通道名: 接口地址去掉路径之后的部分}。

    例：provider 是 {"a": {"options": {"baseURL": "http://<地址一>/v1", "proxy": true}}, "b": {"options": {"baseURL": "http://<地址二>/v1"}}} 时返回的配置里
        a 的 options 没有 proxy 这一项，b 原样；要转发的通道是 {"a": SplitResult(scheme='http', netloc='<地址一>', path='/v1')}。
    抛错：
    - ModelUnavailable（503）：标了 proxy 的通道没有 http 或 https 的接口地址、地址写成了 {env:变量名}（转发入口要在 Studio 这边就知道地址），或者通道名不能放进路径。
      消息里只有通道名，不带地址。
    """
    config = json.loads(json.dumps(config))
    proxied = {}
    for name, provider in (config.get('provider') or {}).items():
        options = provider.get('options') if isinstance(provider, dict) else None
        if not isinstance(options, dict) or not options.pop('proxy', None):
            continue
        raw = options.get('baseURL')
        base = urlsplit(raw) if isinstance(raw, str) else None
        if base is None or base.scheme not in ('http', 'https') or not base.netloc or '{env:' in raw or not NAME.match(name):
            raise errors.ModelUnavailable(f'{name} 这个通道标了 proxy，要在配置里直接写出它 http 或 https 的接口地址。')
        proxied[name] = base
    return config, proxied


def rewrite(config, proxied, relay):
    """把要转发的通道的接口地址换成转发入口的地址，并给它们加上认凭据的请求头；返回改好的配置。
    例：转发入口在 127.0.0.1 的 5000 端口、凭据是 t1 时，a 的 options 变成
        {"baseURL": "http://127.0.0.1:5000/a/v1", "apiKey": "…", "headers": {"X-Studio-Channel": "t1"}}。
    """
    for name, base in proxied.items():
        options = config['provider'][name]['options']
        options['baseURL'] = f'http://127.0.0.1:{relay.port}/{name}{base.path}'
        options['headers'] = {**(options.get('headers') or {}), HEADER: relay.token}
    return config


def serve(proxied, proxy):
    """起转发入口：只监听回环地址、端口随机，在守护线程里服务；返回它（port、token，close() 用来停掉它）。

    proxied 是 split() 的第二份返回值，proxy 是代理地址（http://…）或空串（空串就是直连上游，测试里用）。
    """
    token = secrets.token_urlsafe(24)
    expected = token.encode()
    upstream = {name: f'{base.scheme}://{base.netloc}' for name, base in proxied.items()}

    class Relay(BaseHTTPRequestHandler):
        """收到的每个请求都转给路径第一段点名的那个通道。"""

        protocol_version = 'HTTP/1.1'

        def _deny(self, status, text):
            """回一个带 Content-Length 的短回答，然后把这次连接关掉。"""
            body = json.dumps({'error': {'message': text, 'type': 'studio_channel_error'}}, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def _body(self):
            """读出请求体：按 Content-Length 读；上游的客户端用分块发送时按块读。"""
            if (length := int(self.headers.get('Content-Length') or 0)):
                return self.rfile.read(length)
            if 'chunked' not in self.headers.get('Transfer-Encoding', '').lower():
                return None
            parts = []
            while size := int(self.rfile.readline().split(b';')[0].strip() or b'0', 16):
                parts.append(self.rfile.read(size))
                self.rfile.readline()
            self.rfile.readline()
            return b''.join(parts)

        def _relay(self):
            """把这次请求经代理（或者直连）送给通道的接口，回答原样流回去。"""
            origin = upstream.get(self.path.lstrip('/').partition('/')[0])
            if origin is None or not hmac.compare_digest(self.headers.get(HEADER, '').encode(), expected):
                return self._deny(403, '转发入口不认这个请求。')
            # 请求行里的路径：通道名之后的部分（带查询串）。例：路径是 /a/v1/chat?x=1 时是 /v1/chat?x=1。
            target = '/' + self.path.lstrip('/').partition('/')[2]
            body = self._body()
            if body is None and self.command not in ('GET', 'HEAD', 'DELETE', 'OPTIONS'):
                return self._deny(411, '请求要带 Content-Length。')
            headers = {k: v for k, v in self.headers.items() if k.lower() not in SKIP}
            headers['Host'] = urlsplit(origin).netloc
            if body is not None:
                headers['Content-Length'] = str(len(body))
            # 上游是 http 时直接把整条地址交给代理（代理按请求行里的绝对地址转发）；是 https 时先经 CONNECT 建隧道，再按普通请求发。
            parts = urlsplit(origin)
            through = (urlsplit(proxy).hostname, urlsplit(proxy).port or 80) if proxy else (parts.hostname, parts.port or 80)
            connection = http.client.HTTPConnection(*through, timeout=CONNECT)
            sent = target
            if proxy and parts.scheme == 'https':
                connection.set_tunnel(parts.hostname, parts.port or 443)
            elif proxy:
                sent = origin + target
            try:
                connection.request(self.command, sent, body=body, headers=headers)
                response = connection.getresponse()
            except OSError:
                connection.close()
                return self._deny(502, '通道的接口连不上。')
            self.send_response(response.status)
            for key, value in response.getheaders():
                # 长度和分块的说法留在这一段连接里：下面按读到多少写多少、写完关连接。
                if key.lower() not in ('content-length', 'transfer-encoding', 'connection', 'keep-alive'):
                    self.send_header(key, value)
            self.send_header('Connection', 'close')
            self.end_headers()
            try:
                while chunk := response.read1(CHUNK):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                connection.close()
            self.close_connection = True

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _relay

        def log_message(self, *args):
            """不写访问日志：请求头里带着模型的凭据。"""

    server = ThreadingHTTPServer(('127.0.0.1', 0), Relay)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name='studio-channels', daemon=True).start()
    return SimpleNamespace(port=server.server_address[1], token=token, upstream=upstream,
                           close=lambda: (server.shutdown(), server.server_close()))


def prepare(config, proxy):
    """启动服务之前的一步：标了 proxy 的通道、并且有代理可用时，起转发入口并改写配置；返回 (交给服务的配置, 转发入口或 None)。

    没有标 proxy 的通道、或者没有配代理时，转发入口是 None，配置只是去掉了 proxy 标记（通道的接口多半连不上，由模型接口自己报错）。
    process.py 把转发入口记下来，服务停止时调它的 close()。
    """
    config, proxied = split(config)
    if not proxied or not proxy:
        return config, None
    relay = serve(proxied, proxy)
    return rewrite(config, proxied, relay), relay
