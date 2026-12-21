"""Bridge model gateway ports between Docker and the server.

The two sides meet on Unix sockets under /relay, one per port:
    /relay/model-<端口>.sock
host side   (host network):      listens on the sockets, each forwards to 127.0.0.1:<端口> on the host
sandbox side (engine network):   listens on <引擎网桥地址>:<端口>, each forwards to its socket
例：端口是 8317 时，sandbox 一侧监听 <引擎网桥地址>:8317 并转到 /relay/model-8317.sock，
    host 一侧再从同一个 socket 转到宿主机的 127.0.0.1:8317。
Task containers reach the host gateways through the container gateway, so that is the address
the sandbox side binds to.

The bridge address is the machine setting network.container_gateway (configs/machine.toml).
scripts/docker-local.sh reads it and hands it to the sandbox container as MODEL_RELAY_BIND;
this file is bind-mounted into the container, so a restarting container reads it again.
A relay container that has to restart without MODEL_RELAY_BIND exits with a message:
docker-local.sh replaces such containers before starting them.

Usage (ports are the model relay ports declared by the project, first one is the machine
setting network.model_relay_port):
    python /model-relay.py host 8317 18817 ...
    MODEL_RELAY_BIND=<引擎网桥地址> python /model-relay.py sandbox 8317 18817 ...
"""
import asyncio
import os
import sys
from pathlib import Path


def sandbox_bind():
    """引擎网桥地址：docker-local.sh 创建 sandbox 一侧的容器时以环境变量交进来。

    例：创建容器时给的是 MACHINE_CONTAINER_GATEWAY 的值，这里原样返回。
    没有时直接退出并说明原因：绑在一个猜出来的地址上只会得到连不上的模型中继。
    """
    bind = os.environ.get("MODEL_RELAY_BIND", "").strip()
    if not bind:
        sys.exit("MODEL_RELAY_BIND is not set; the sandbox relay is created by scripts/docker-local.sh"
                 " from network.container_gateway in configs/machine.toml")
    return bind


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    finally:
        if writer.can_write_eof():
            writer.write_eof()


async def bridge(reader, writer, connect):
    other = None
    try:
        upstream, other = await connect()
        await asyncio.gather(pipe(reader, other), pipe(upstream, writer))
    except (OSError, ConnectionError):
        pass
    finally:
        writer.close()
        if other is not None:
            other.close()


async def serve(mode, ports):
    if mode not in ("host", "sandbox") or not ports:
        sys.exit(__doc__)
    servers = []
    for port in ports:
        path = f"/relay/model-{port}.sock"
        if mode == "host":
            Path(path).unlink(missing_ok=True)

            def accept(reader, writer, port=port):
                return bridge(reader, writer, lambda: asyncio.open_connection("127.0.0.1", port))

            server = await asyncio.start_unix_server(accept, path)
        else:

            def accept(reader, writer, path=path):
                return bridge(reader, writer, lambda: asyncio.open_unix_connection(path))

            server = await asyncio.start_server(accept, sandbox_bind(), port)
        servers.append(server)
    await asyncio.gather(*(server.serve_forever() for server in servers))


asyncio.run(serve(sys.argv[1] if len(sys.argv) > 1 else "", tuple(map(int, sys.argv[2:]))))
