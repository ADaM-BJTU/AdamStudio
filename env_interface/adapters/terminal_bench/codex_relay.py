"""Codex ACP 运行期间的宿主机请求中继：在本地 Unix 套接字上收 HTTP 请求，转发给 上游网关 的 Responses API。

位置：题目容器里的 Codex 把请求发给容器内的预算中继（评测的 tb21_acp/codex_budget.py），
  后者经 Unix 套接字（挂载到容器内的 /opt/tb21-budget/relay.sock）连到本模块；本模块再经宿主机的下载代理转到 config.acp.json 的 codex.base_url。
runner.EvaluationRunner.execute() 在每次 Codex ACP 运行前启动它，运行结束即关闭。

协议（请求方向：容器 → 本模块 → 上游网关）：
- 只接受 POST /responses（生成请求）和 POST /responses/input_tokens（输入 token 计数），其他路径回 404；
- Authorization 必须是 "Bearer <密钥>"，用 hmac.compare_digest 比较，不符回 403。
  向 上游网关 转发时带同一个 Authorization，所以容器端和宿主机用同一把密钥，环境变量名见 config.acp.json 的 codex.api_key_env；
- 只转交 Accept、User-Agent、OpenAI-Beta、Originator 四个请求头，再补上 Authorization 与 Content-Type；
- 响应原样回给容器：状态码、Content-Type、正文按 64 KiB 一块流式转发；input_tokens 请求的 Retry-After 也转交。

审计：不记录请求与响应的正文，只在 event_log（运行目录的 codex-relay.jsonl）里逐行追加事件，例如
{"event": "upstream_status", "status": 200, "content_type": "application/json; charset=utf-8",
"request_id": "...", "retry_after": null}；连不上上游时是 {"event": "upstream_connect_error", "error_type": "..."}。
"""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import hmac
import json
import os
from socketserver import ThreadingMixIn, UnixStreamServer
import socket
import threading
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


class _UnixHTTPConnection(HTTPConnection):
    """经 Unix 套接字发送 HTTP 请求的客户端：用法同 HTTPConnection，只是 connect() 连的是本地套接字文件。"""
    def __init__(self, socket_path, timeout=120):
        """socket_path 是本地套接字文件；timeout 是连接与读写的超时秒数，默认 120。

        主机名只是占位。
        """
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self):
        """创建 AF_UNIX 套接字并连到 socket_path。"""
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


class _ThreadingUnixHTTPServer(ThreadingMixIn, UnixStreamServer):
    """每个请求一个线程的 Unix 套接字 HTTP 服务器。

    线程都是守护线程，主线程退出时不等待它们。
    """
    daemon_threads = True
    allow_reuse_address = True


def _handler(api_key, base_url, proxy_url, event_log):
    """构造处理请求的 Handler 类，把密钥、上游地址、代理和审计日志路径闭包进类里。"""
    class Handler(BaseHTTPRequestHandler):
        """只处理 POST；校验、转发、审计和回写都在 do_POST() 里。"""
        def log_message(self, *_):
            """关掉默认的访问日志：本模块运行在评测的后台子进程里，stderr 会进入 launch.log。"""
            pass

        def audit(self, **event):
            """把一条事件追加到审计日志，每个事件一行 JSON。"""
            with open(event_log, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(event) + chr(10))

        def do_POST(self):
            """处理一个 POST：核对路径和密钥，转发给 上游网关，把响应流式回给容器。

            步骤：路径不在两个允许值之内回 404；Authorization 不匹配回 403；读取请求体，
              只带必要的请求头经代理发给 base_url + 路径；连不上上游（URLError、超时、OSError）回 502；否则把上游的状态码、Content-Type 和正文原样回写，并把状态记进审计日志。
            HTTPError（上游回了 4xx/5xx）不当作连接失败，响应照常回给容器。
            """
            # 两个路径分别对应生成请求和输入 token 计数；容器内的 codex_budget.py 只请求这两项。
            if self.path not in ("/responses", "/responses/input_tokens"):
                self.send_error(404)
                return
            # 常数时间比较，避免用响应时间判断密钥前缀是否正确。
            expected = "Bearer " + api_key
            if not hmac.compare_digest(self.headers.get("Authorization", ""), expected):
                self.send_error(403)
                return
            # 请求体原样转发，本模块不解析它。
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            # 只转交协议需要的四个请求头，再补上认证与内容类型。
            headers = {key: self.headers[key] for key in
                       ("Accept", "User-Agent", "OpenAI-Beta", "Originator")
                       if key in self.headers}
            headers.update({"Authorization": expected, "Content-Type": "application/json"})
            request = Request(base_url.rstrip("/") + self.path, data=body,
                              headers=headers, method="POST")
            # ProxyHandler 的参数是 {协议: 代理地址}：只有 https 请求走配置的代理。
            opener = build_opener(ProxyHandler({"https": proxy_url}))
            try:
                # 计数请求要快，超时 10 秒；生成请求可能很长，给 120 秒。
                timeout = 10 if self.path.endswith("/input_tokens") else 120
                response = opener.open(request, timeout=timeout)
            except HTTPError as error:
                response = error
            except (URLError, TimeoutError, OSError) as error:
                self.audit(event="upstream_connect_error", error_type=type(error).__name__)
                self.send_error(502)
                return
            # HTTPError 也当响应对象用：它的状态码、头和正文正是要回给容器的内容。
            with response:
                # Content-Type 缺省按 JSON 处理。
                content_type = response.headers.get("Content-Type", "application/json")
                self.audit(event="upstream_status", status=response.code,
                           content_type=content_type,
                           request_id=response.headers.get("x-request-id"),
                           retry_after=response.headers.get("retry-after"))
                self.send_response(response.code)
                self.send_header("Content-Type", content_type)
                # 把网关的计数重试时间交给容器端预算中继。
                if self.path.endswith("/input_tokens") and (retry_after := response.headers.get("Retry-After")):
                    self.send_header("Retry-After", retry_after)
                self.end_headers()
                try:
                    # 逐块转发而不是一次读完：生成响应可能是 SSE 流，边到边转。
                    while chunk := response.read1(65536):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

    return Handler


class CodexResponsesRelay:
    """一次 Codex ACP 运行的宿主机中继：构造时在 socket_path 上监听，start() 后在后台线程服务，close() 关闭。

    例：run-20261213T033809-e2da6fcd 的 socket_path 是 <项目根>/runtime/docker/terminal-bench-2.1/socket/ tb21-809-e2da6fcd.sock（名字里的 12 位取自 run_id 的末尾），
      运行结束后套接字文件被删除。
    """

    def __init__(self, socket_path, *, api_key, base_url, proxy_url, event_log):
        """在 socket_path 上创建服务器，此时还不服务。

        api_key 用来校验容器端的请求并向上游认证；base_url 是 上游网关 的地址；proxy_url 是访问它要走的代理，None 表示直连；event_log 是审计事件的 JSONL 文件。
        """
        self.socket_path = str(socket_path)
        self.server = _ThreadingUnixHTTPServer(
            self.socket_path, _handler(api_key, base_url, proxy_url, event_log))
        self.thread = None

    def start(self):
        """放开套接字的权限，在守护线程里开始服务，返回 self。"""
        # 套接字被只读挂进题目容器，容器里的进程不是它的创建者，所以权限放开到所有用户可读写。
        os.chmod(self.socket_path, 0o666)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self):
        """停止服务线程、关闭服务器并删除套接字文件；文件已不存在时忽略。

        尚未 start() 时只做删除。
        """
        if self.thread is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=3)
            self.thread = None
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
