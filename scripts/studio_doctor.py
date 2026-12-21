"""自检当前检出目录下的 Studio，不发送模型请求，也不执行评测。

例：./studio.sh doctor 检查前端和本地题库；加 --assistant 时还要求模型配置齐全。
本机配置是 .env、env_studio/opencode.json、envscaler/shared/llm.yaml 和 configs/machine.toml，检查结果不含凭据值和地址。
"""
import argparse
import json
import os
import subprocess
import sys
from urllib.parse import urlsplit

from dotenv import load_dotenv
from yaml import YAMLError

from env_interface.registry import failures
from env_studio.backend.main import app
from env_studio.backend.evaluation import center
from env_studio.backend.opencode import process
from env_studio.backend.platform import errors, project
from harnesses.opencode.profile import binary
from tools import machine_config
from tools.llm_config import load_settings


def check_studio():
    """验证首页入口、题目和运行声明，例：缺少下载的原题时不能把不可预览的题列为可用。

    本地一道题都没有算通过：公开版不随包分发任何评测的题包和数据，题目要按 NOTICE.md 所列的上游另行获取，或自己接入。
    例：刚检出的公开版运行 ./studio.sh doctor 时打印"Studio 正常：本地没有题目…"。
    """
    if sys.version_info[:2] != (3, 12):
        raise ValueError('Python 版本不匹配')
    if not (project.ROOT / 'env_studio/frontend/dist/index.html').is_file() or not app.routes:
        raise ValueError('未构建前端')
    load_settings(project.ROOT / 'envscaler/shared/llm.yaml')
    tasks = project.api.list_tasks()
    if failures():
        raise ValueError('题库加载不完整')
    if tasks:
        first = tasks[0]
        if not project.api.preview(first['benchmark'], first['task_id'])['instruction']:
            raise ValueError('题面为空')
        count = f'{len(tasks)} 道本地题目，首题可预览。'
    else:
        count = '本地没有题目：题包与数据不随公开版分发，按 NOTICE.md 所列的上游自行获取，或接入自己的评测。'
    for benchmark in center.benchmarks():
        center.options(benchmark['benchmark'])
    print(f'Studio 正常：{count}未检查评测专用运行环境。')


def check_machine():
    """列出本机设置里还没填、不填有后果的项（地址、代理、网段）；只打印项名和后果，不打印值。

    例：还没有 configs/machine.toml 时打印"本机设置未填 4 项：network.container_gateway（…）；…"。
    """
    unset = machine_config.unset()
    if unset:
        print('本机设置未填 ' + str(len(unset)) + ' 项：' + '；'.join(f'{key}（{without}）' for key, without in unset)
              + '。在 configs/machine.toml 里填写，每一项的含义见 configs/machine.example.toml。')
    else:
        print('本机设置齐全：地址、代理和网段都已填写。')


def check_assistant():
    """检查运行时版本和默认模型所在的服务；缺少密钥只打印环境变量名。

    默认模型所在的通道有两类（env_studio/backend/opencode/process.py 的 declares）：
    - 自定义接口：通道里写了 npm 包或接口地址，地址和模型都由 env_studio/opencode.json 声明，模板里的占位值要换成真实的；
    - 服务内置的服务：在 /connect 页面用登录授权或 API Key 连上的，启用着就算有，模型清单随服务本身来，这里不检查地址和模型声明。
    """
    root = project.ROOT
    version = json.loads((root / 'configs/sources.lock.json').read_text())['runtimes']['opencode']
    actual = subprocess.check_output([binary(), '--version'], text=True, timeout=15, stderr=subprocess.DEVNULL)
    if actual.strip().split()[-1].removeprefix('v') != version:
        print(f'请安装项目指定的 OpenCode {version}。')
        return False
    for file in ('.opencode/agents/studio.md', '.opencode/agents/preview.md', '.opencode/plugins/studio.ts'):
        if not (root / file).is_file():
            print(f'缺少 {file}，请确认复制了隐藏目录。')
            return False
    config = process.configuration()
    model = process.default_model()
    providers = config.get('provider')
    entry = providers.get(model['providerID']) if isinstance(providers, dict) else None
    entry = entry if isinstance(entry, dict) else {}
    options = entry.get('options') if isinstance(entry.get('options'), dict) else {}
    issues = []
    if model['providerID'] not in config['enabled_providers']:
        issues.append('启用默认模型所在的服务')
    if process.declares(config, model['providerID']):
        url = urlsplit(options.get('baseURL') or '')
        models = entry.get('models') if isinstance(entry.get('models'), dict) else {}
        declared = models.get(model['id'])
        name = declared.get('id') if isinstance(declared, dict) else None
        if url.scheme not in ('https', 'http') or not url.hostname or url.hostname.endswith('.invalid') or url.username:
            issues.append('填写模型 baseURL')
        if not name or name == 'replace-with-model-id':
            issues.append('填写模型 id')
    # 凭据只在写了的时候要求是 {env:变量名} 引用：登录授权连上的服务没有 apiKey，不要密钥的本地接口也可以不写。
    if 'apiKey' in options and not process.REFERENCE.fullmatch(options['apiKey']):
        issues.append('将 apiKey 改成 {env:变量名} 引用')
    load_dotenv(root / '.env', interpolate=False)
    missing = [key for key in process.references(config) if not os.getenv(key)]
    if missing:
        issues.append('在 .env 设置 ' + '、'.join(missing))
    if issues:
        print('Adam 未配置完成：' + '；'.join(issues) + '。')
        return False
    print(f'Adam 配置检查通过：OpenCode {version}。未向模型服务发送请求。')
    if not process.web(config):
        print('联网检索未开启（可选）：在 /connect 页面的「联网检索」里填 Exa 的 API Key 即可开启，不用改配置文件。')
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assistant', action='store_true', help='Adam 未配置时也返回非零退出码')
    args = parser.parse_args()
    try:
        check_studio()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, YAMLError) as exc:
        print(f'Studio 检查失败（{type(exc).__name__}），请核对评测配置与题包并运行 ./studio.sh setup。')
        return 1
    try:
        check_machine()
    except machine_config.MachineConfigError as exc:
        print(f'本机设置检查失败：{exc}')
    try:
        ready = check_assistant()
    except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        # 领域异常（StudioError）的说明本来就是写给用户看的，也不带读到的配置内容，原样给出；其余异常只报类型。
        reason = str(exc) if isinstance(exc, errors.StudioError) else f'{type(exc).__name__}，请核对运行时和 env_studio/opencode.json。'
        print(f'Adam 检查失败：{reason}')
        ready = False
    return int(args.assistant and not ready)


if __name__ == '__main__':
    sys.exit(main())
