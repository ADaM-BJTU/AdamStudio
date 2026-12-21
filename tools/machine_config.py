#!/usr/bin/env python3
"""本机设置：地址、代理、网段这些只对当前这台机器成立的值，统一写在一份文件里。

磁盘上的样子：
    configs/machine.example.toml   模板，进 Git：由 SETTINGS 生成，每一项都带含义、默认值和不填的后果
    configs/machine.toml           本机的值，从模板复制后填写，不进 Git

每一项登记在 SETTINGS 里，有五个要素：
- 键：配置文件里的"小节.名字"，例：network.container_gateway；
- 环境变量：给 Shell 脚本用的名字，例：MACHINE_CONTAINER_GATEWAY，值优先于配置文件；
- 默认值：本机文件和环境变量都没有时用的值，空串表示"未设置"；
- 含义：它是什么、哪里会用到；
- 不填的后果：未设置时哪些功能不可用；写成 None 表示不填也是一种正常选择（例：不用代理）。

取值有四种方式：
- Python：get('network.container_gateway')；字符串里的 ${network.container_gateway} 用 expand() 展开，
  整份字典或列表用 expand_all()；
- Shell：先 eval "$(python3 tools/machine_config.py env)"，再读 MACHINE_ 开头的环境变量；
- Docker 守护进程只认静态 JSON：daemon_config() 按用途生成；
- 人和助手：check 列出每一项的含义、现在的值来自哪里，未设置的标出来。

除登记的项以外还有两个算出来的值，同样可以写在 ${} 里，也会导出：
- network.model_relay_url：模型中继在容器里的地址，例：http://<容器网关>:8317；
- network.no_proxy：不走代理的本机地址清单，由网关、网桥网段、地址池和 extra_no_proxy 拼成，
  例：localhost,127.0.0.1,::1,<容器网关>,host.docker.internal,172.18.0.0/24,172.20.0.0/16。

命令行：
    python3 tools/machine_config.py check                       列出每一项；未设置的项排在前面
    python3 tools/machine_config.py env                         输出可供 eval 的 export 语句
    python3 tools/machine_config.py daemon-config [benchmark]   输出 Docker 守护进程的配置 JSON
    python3 tools/machine_config.py example                     输出模板的内容
"""
from __future__ import annotations

import ipaddress
import json
import os
import shlex
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / 'configs' / 'machine.toml'
TEMPLATE = ROOT / 'configs' / 'machine.example.toml'

#: 键 → (环境变量, 默认值, 含义, 不填的后果)。
#: 默认值是元组的项在配置文件里写成数组。
SETTINGS = {
    'network.container_gateway': (
        'MACHINE_CONTAINER_GATEWAY', '',
        '容器访问宿主机的地址，通常是专用 Docker 引擎网桥的首个地址；容器里的模型请求和代理都经它',
        '容器里的模型请求和容器代理不可用'),
    'network.host_proxy': (
        'MACHINE_HOST_PROXY', '',
        '宿主机上出网用的代理地址',
        None),
    'network.container_proxy': (
        'MACHINE_CONTAINER_PROXY', '',
        '容器里用的代理地址，通常是 http://<容器网关>:<代理端口>',
        None),
    'network.model_relay_port': (
        'MACHINE_MODEL_RELAY_PORT', 8317,
        '宿主机上模型中继的端口；容器里的模型地址由它和容器网关拼成',
        None),
    'network.codex_api_base': (
        'MACHINE_CODEX_API_BASE', '',
        'Codex ACP 调用模型用的接口地址，以 /v1 结尾',
        '用到 Codex ACP 的评测跑不起来'),
    'network.extra_no_proxy': (
        'MACHINE_EXTRA_NO_PROXY', (),
        '除了本机地址以外不走代理的地址，每项一个地址或网段',
        None),
    'docker.bridge': (
        'MACHINE_DOCKER_BRIDGE', '',
        '专用 Docker 引擎的网桥地址，带前缀，对应 dockerd 的 --bip；例：172.18.0.1/24',
        '专用 Docker 引擎起不来'),
    'docker.address_pool': (
        'MACHINE_DOCKER_POOL', '',
        '自动创建的容器网络用的地址池，对应 dockerd 的 --default-address-pool；例：172.20.0.0/16',
        '专用 Docker 引擎起不来'),
    'docker.default_engine_proxy': (
        'MACHINE_DOCKER_DEFAULT_PROXY', '',
        '不带用途启动的 Docker 引擎出网用的代理地址；留空时同 network.container_proxy',
        None),
    'docker.registry_mirrors': (
        'MACHINE_DOCKER_REGISTRY_MIRRORS', (),
        'Docker 守护进程用的镜像仓库镜像站，每项一个地址',
        None),
}

#: 算出来的值：键 → 环境变量。
DERIVED = {
    'network.model_relay_url': 'MACHINE_MODEL_RELAY_URL',
    'network.no_proxy': 'MACHINE_NO_PROXY',
}
ENV_TO_KEY = {env: key for key, (env, _, _, _) in SETTINGS.items()} | DERIVED


class MachineConfigError(Exception):
    """配置文件读不懂或某一项的类型不对；消息里写明是哪一项。"""


_cache = {'stamp': None, 'values': {}}


def _file_values():
    """本机文件里的值，按小节合并成"小节.名字"的键；文件不存在时是空字典。

    按文件的修改时间和大小缓存：同一次调用里反复取值只读一次文件，文件改了下一次取值就能读到。
    """
    try:
        stat = PATH.stat()
    except FileNotFoundError:
        return {}
    stamp = (stat.st_mtime_ns, stat.st_size)
    if _cache['stamp'] == stamp:
        return _cache['values']
    try:
        with PATH.open('rb') as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise MachineConfigError(f'{PATH.relative_to(ROOT)} 格式有误：{error}') from error
    values = {}
    for section, rows in data.items():
        if not isinstance(rows, dict):
            raise MachineConfigError(f'{PATH.relative_to(ROOT)} 的 {section} 应当是一个小节')
        for name, value in rows.items():
            key = f'{section}.{name}'
            if key not in SETTINGS:
                raise MachineConfigError(f'{PATH.relative_to(ROOT)} 里的 {key} 不是本机设置的项；可用的项见 {TEMPLATE.relative_to(ROOT)}')
            default = SETTINGS[key][1]
            if isinstance(default, tuple):
                if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                    raise MachineConfigError(f'{key} 应当是字符串数组')
                value = tuple(value)
            elif not isinstance(value, type(default)):
                raise MachineConfigError(f'{key} 应当是{type(default).__name__}')
            values[key] = value
    _cache.update(stamp=stamp, values=values)
    return values


def get(key):
    """一项的值：环境变量优先，其次本机文件，最后默认值。

    例：本机文件写的是 container_gateway = "172.18.0.1" 时，get('network.container_gateway') 返回 '172.18.0.1'；
    环境变量 MACHINE_CONTAINER_GATEWAY 另有值时返回环境变量里的。
    """
    if key in DERIVED:
        return _derived(key)
    if key not in SETTINGS:
        raise KeyError(f'{key} 不是本机设置的项；可用的项见 {TEMPLATE.relative_to(ROOT)}')
    env, default, _, _ = SETTINGS[key]
    from_env = os.environ.get(env)
    if from_env:
        return tuple(from_env.split(',')) if isinstance(default, tuple) else type(default)(from_env)
    return _file_values().get(key, default)


def relay_url():
    """模型中继在容器里的地址；没填容器网关时是空串。

    例：网关是 172.18.0.1、端口是 8317 时返回 'http://172.18.0.1:8317'。
    """
    gateway = get('network.container_gateway')
    return f'http://{gateway}:{get("network.model_relay_port")}' if gateway else ''


def bridge_subnet():
    """网桥所在的网段；没填网桥或写法不是带前缀的地址时是空串。

    例：网桥是 172.18.0.1/24 时返回 '172.18.0.0/24'。
    """
    bridge = get('docker.bridge')
    try:
        return str(ipaddress.ip_network(bridge, strict=False)) if bridge else ''
    except ValueError:
        return ''


def no_proxy():
    """不走代理的本机地址清单，逗号分隔。

    由固定的本机回环地址、容器网关、网桥网段、地址池和 extra_no_proxy 拼成，空项跳过。
    例：网关 172.18.0.1、网桥 172.18.0.1/24、地址池 172.20.0.0/16 时返回
    'localhost,127.0.0.1,::1,172.18.0.1,host.docker.internal,172.18.0.0/24,172.20.0.0/16'。
    """
    parts = ['localhost', '127.0.0.1', '::1', get('network.container_gateway'), 'host.docker.internal',
             bridge_subnet(), get('docker.address_pool'), *get('network.extra_no_proxy')]
    return ','.join(dict.fromkeys(str(part) for part in parts if part))


def _derived(key):
    if key == 'network.model_relay_url':
        return relay_url()
    if key == 'network.no_proxy':
        return no_proxy()
    raise KeyError(key)


def expand(text):
    """展开字符串里的 ${键}；键是本机设置的项或算出来的值。

    例：expand('http://${network.container_gateway}:8080') 在网关是 172.18.0.1 时返回 'http://172.18.0.1:8080'。
    """
    for key in list(SETTINGS) + list(DERIVED):
        text = text.replace('${' + key + '}', str(_derived(key) if key in DERIVED else get(key)))
    return text


def expand_all(value):
    """对字典、列表里的每个字符串做 expand()，其他类型原样返回。

    例：expand_all({'a': ['x', '${network.container_gateway}']}) 返回 {'a': ['x', '172.18.0.1']}。
    """
    if isinstance(value, str):
        return expand(value)
    if isinstance(value, list):
        return [expand_all(item) for item in value]
    if isinstance(value, dict):
        return {key: expand_all(item) for key, item in value.items()}
    return value


def load_json(path):
    """读一份 JSON 配置并展开其中的 ${键}。

    例：配置里写的是 "container_host": "${network.container_gateway}" 时，返回的字典里这一项是本机的网关地址。
    """
    return expand_all(json.loads(Path(path).read_text(encoding='utf-8')))


def daemon_config(scope='benchmark'):
    """Docker 守护进程的配置。

    scope 是 'benchmark'（带用途启动的引擎，题目容器经它出网）或 'default'（不带用途启动的引擎）。
    两者的代理地址可以不同，例：默认引擎走另一个端口的代理；不走代理的地址都是 no_proxy()。

    例：daemon_config('benchmark') 在容器代理是 http://172.18.0.1:7890 时返回
    {'proxies': {'http-proxy': 'http://172.18.0.1:7890', 'https-proxy': 'http://172.18.0.1:7890', 'no-proxy': <清单>}, 'registry-mirrors': []}。
    """
    if scope not in ('benchmark', 'default'):
        raise MachineConfigError(f'未知的引擎用途：{scope}；可用的是 benchmark 或 default')
    if scope == 'benchmark':
        proxy = get('network.container_proxy')
    else:
        proxy = get('docker.default_engine_proxy') or get('network.container_proxy')
    # 没填代理时三项留空串：读这份配置的脚本按固定的小节取值，空串表示不走代理。
    proxies = {'http-proxy': proxy, 'https-proxy': proxy, 'no-proxy': no_proxy()}
    return {'proxies': proxies, 'registry-mirrors': list(get('docker.registry_mirrors'))}


def unset():
    """未设置、且不填有后果的项：[(键, 不填的后果)]。

    例：本机没填容器网关和网桥时返回 [('network.container_gateway', '容器里的模型请求和容器代理不可用'), ('docker.bridge', '专用 Docker 引擎起不来')]。
    """
    return [(key, spec[3]) for key, spec in SETTINGS.items() if spec[3] and not get(key)]


def exports():
    """给 Shell 用的 export 语句，每项一条；数组用逗号连接。

    例：exports() 里有一条是 "export MACHINE_CONTAINER_GATEWAY=172.18.0.1"。
    """
    lines = []
    for key, (env, _, _, _) in SETTINGS.items():
        value = get(key)
        text = ','.join(value) if isinstance(value, tuple) else str(value)
        lines.append(f'export {env}={shlex.quote(text)}')
    for key, env in DERIVED.items():
        lines.append(f'export {env}={shlex.quote(str(_derived(key)))}')
    return lines


def rows():
    """check 打印的行：[(键, 环境变量, 值, 来源)]。

    来源是"环境变量"、"本机文件"、"默认值"或"未设置"；未设置的行排在最前面。
    例：本机文件写了网关时，('network.container_gateway', 'MACHINE_CONTAINER_GATEWAY', '172.18.0.1', '本机文件')。
    """
    file_values = _file_values()
    table = []
    for key, (env, default, _, _) in SETTINGS.items():
        value = get(key)
        if os.environ.get(env):
            source = '环境变量'
        elif key in file_values:
            source = '本机文件'
        elif value == default and value != '':
            source = '默认值'
        else:
            source = '未设置'
        text = ','.join(value) if isinstance(value, tuple) else str(value)
        table.append((key, env, text, source))
    return sorted(table, key=lambda row: row[3] != '未设置')


def example():
    """模板的内容，由 SETTINGS 生成；configs/machine.example.toml 就是它的输出。"""
    lines = [
        '# 本机设置模板。复制为 configs/machine.toml 后填写本机的值；machine.toml 不进 Git。',
        '# 这份文件由 tools/machine_config.py 的 SETTINGS 生成（python3 tools/machine_config.py example），不要手改。',
        '# 查看本机现在缺什么：python3 tools/machine_config.py check',
        '',
    ]
    section = None
    for key, (_, default, meaning, without) in SETTINGS.items():
        name, _, field = key.partition('.')
        if name != section:
            section = name
            lines += [f'[{name}]', '']
        lines.append(f'# {meaning}。')
        if without:
            lines.append(f'# 不填的后果：{without}。')
        else:
            lines.append('# 可以不填。')
        if isinstance(default, tuple):
            shown = '[' + ', '.join(json.dumps(item) for item in default) + ']'
        elif default == '':
            shown = '""'
        else:
            shown = json.dumps(default)
        lines += [f'{field} = {shown}', '']
    return '\n'.join(lines).rstrip('\n') + '\n'


def _main(argv):
    command = argv[0] if argv else 'check'
    if command == 'check':
        print(f'本机设置：{PATH.relative_to(ROOT)}（{"已创建" if PATH.is_file() else "未创建，全部用默认值"}）')
        missing = unset()
        if missing:
            print(f'未设置 {len(missing)} 项：')
            for key, without in missing:
                print(f'  {key}：{SETTINGS[key][2]}；不填的后果：{without}')
        else:
            print('没有缺的项。')
        print()
        print(f'{"键":34} {"环境变量":30} {"值":24} 来源')
        for key, env, value, source in rows():
            print(f'{key:34} {env:30} {value[:24]:24} {source}')
        for key, env in DERIVED.items():
            print(f'{key:34} {env:30} {str(_derived(key))[:24]:24} 算出来的值')
        return 0
    if command == 'env':
        print('\n'.join(exports()))
        return 0
    if command == 'daemon-config':
        print(json.dumps(daemon_config(argv[1] if len(argv) > 1 else 'benchmark'), indent=2, ensure_ascii=False))
        return 0
    if command == 'example':
        sys.stdout.write(example())
        return 0
    print('用法：python3 tools/machine_config.py {check|env|daemon-config [benchmark|default]|example}', file=sys.stderr)
    return 2


if __name__ == '__main__':
    try:
        sys.exit(_main(sys.argv[1:]))
    except MachineConfigError as error:
        print(f'{error}', file=sys.stderr)
        sys.exit(2)
