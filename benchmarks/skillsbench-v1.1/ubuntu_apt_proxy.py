"""统一把题目容器的网络请求经宿主机上的代理转发到镜像源。

代理地址来自本机设置 network.host_proxy（configs/machine.toml）：docker-compose.yaml 把它作为环境变量 MACHINE_HOST_PROXY 交给本服务。
"""

import os
import select
import socket
import socketserver
from urllib.parse import urlsplit, urlunsplit
from pathlib import Path


# socket 名里的 7897 是沿用下来的标识，与 docker-compose.yaml 的 proxy-7897-bridge 对上；实际的代理端口来自本机设置。
SOCKET_PATH = Path("/proxy/proxy-7897.sock")


def _upstream():
    """宿主机上的代理，返回 (主机, 端口)。

    例：MACHINE_HOST_PROXY 是 http://127.0.0.1:7897 时返回 ("127.0.0.1", 7897)。
    没有这个变量时直接退出并说明原因：这个服务只做转发，不知道宿主机代理就没有可转发的地址。
    """
    raw = os.environ.get("MACHINE_HOST_PROXY", "").strip()
    if not raw:
        raise SystemExit("MACHINE_HOST_PROXY is not set: network.host_proxy in configs/machine.toml")
    url = urlsplit(raw)
    return url.hostname or "127.0.0.1", url.port or (443 if url.scheme == "https" else 80)


UPSTREAM = _upstream()

# 这些镜像只改写明文 HTTP 请求。HTTPS CONNECT 保留原始域名，避免
# 在没有 TLS 中间人证书的情况下破坏证书校验，仍然统一经过宿主机代理。
HTTP_MIRRORS = {
    "deb.debian.org": "mirrors.tuna.tsinghua.edu.cn",
    "security.debian.org": "mirrors.tuna.tsinghua.edu.cn",
    "archive.ubuntu.com": "mirrors.tuna.tsinghua.edu.cn",
    "security.ubuntu.com": "mirrors.tuna.tsinghua.edu.cn",
    "dlcdn.apache.org": "mirrors.tuna.tsinghua.edu.cn",
}


def rewrite_http_request(request):
    """把 APT 和 Apache 的明文 HTTP 请求改到清华镜像。"""
    header, separator, body = request.partition(b"\r\n")
    parts = header.split()
    if len(parts) != 3:
        return request

    method, target, version = parts
    if method == b"CONNECT":
        return request

    try:
        parsed = urlsplit(target.decode("ascii"))
    except UnicodeDecodeError:
        return request
    mirror = HTTP_MIRRORS.get(parsed.hostname or "")
    if parsed.scheme != "http" or mirror is None:
        return request

    path = parsed.path or "/"
    if parsed.hostname == "dlcdn.apache.org":
        path = "/apache" + path
    rewritten = urlunsplit(("http", mirror, path, parsed.query, parsed.fragment)).encode("ascii")
    new_header = b" ".join((method, rewritten, version))
    lines = request.split(b"\r\n")
    for index, line in enumerate(lines):
        if line.lower().startswith(b"host:"):
            lines[index] = b"Host: " + mirror.encode("ascii")
            break
    lines[0] = new_header
    return b"\r\n".join(lines)


def read_request(stream):
    """读取代理请求的请求行和请求头。"""
    first_line = stream.readline(65536)
    if not first_line or len(first_line.split()) != 3:
        return None

    headers = bytearray()
    while True:
        line = stream.readline(65536)
        if not line:
            return None
        headers.extend(line)
        if line == b"\r\n":
            break
    return first_line + bytes(headers)


def relay(client, upstream):
    """在题目容器和宿主机代理之间双向转发。"""
    peers = {client: upstream, upstream: client}
    while peers:
        ready, _, _ = select.select(list(peers), [], [], 300)
        if not ready:
            return
        for source in ready:
            try:
                data = source.recv(65536)
            except OSError:
                return
            if data:
                try:
                    peers[source].sendall(data)
                except OSError:
                    return
                continue
            peer = peers.pop(source)
            try:
                peer.shutdown(socket.SHUT_WR)
            except OSError:
                pass


class ProxyHandler(socketserver.StreamRequestHandler):
    rbufsize = 0

    def handle(self):
        request = read_request(self.rfile)
        if request is None:
            return
        request = rewrite_http_request(request)
        with socket.create_connection(UPSTREAM, timeout=30) as upstream:
            upstream.sendall(request)
            relay(self.request, upstream)


if __name__ == "__main__":
    SOCKET_PATH.unlink(missing_ok=True)
    with socketserver.ThreadingUnixStreamServer(str(SOCKET_PATH), ProxyHandler) as server:
        server.serve_forever()
