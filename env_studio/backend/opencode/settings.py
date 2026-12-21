"""助手的设置：自动压缩的三项和每个模型的上下文窗口（写在 env_studio/opencode.json 里，保存后让托管的服务按新配置重启），以及用户上次在对话里选的模型。

对话快占满模型的上下文窗口时，OpenCode 会把之前的对话压成摘要（compaction）。
什么时候压、压的时候保留多少最近的对话，由配置里的 compaction 决定：
- auto：要不要自动压缩；关掉之后仍然可以手动压缩（输入 /compact，或上下文浮窗里的"立即压缩"）；
- buffer：窗口里留作余量的部分，写成百分数（例："20%"）或 tokens 数，对话涨到"窗口减余量"时开始压缩；
- keep.tokens：压缩时原样保留的最近对话有多少 tokens。

例：env_studio/opencode.json 里是 "compaction": {"auto": false, "buffer": "20%", "keep": {"tokens": 24000}} 时，
    settings() 返回 {'auto': False, 'buffer': '20%', 'keep_tokens': 24000}；没写的项按 OpenCode 的默认值补上。

窗口有多大是模型自己的声明：provider.<名字>.models.<模型>.limit.context，服务判断要不要压缩、上下文用了百分之几都按它算。
浮窗里改的是当前模型的窗口，由 window() 写回这条声明。
例：window('baseline/solver', 200000) 之后文件里这个模型的 limit.context 是 200000（limit.output 不动），下一次请求时服务带着它重启。

保存只改用户改的那几项，文件的其余内容原样保留（只是整个文件会按两格缩进重新排一次版）。

用户在对话里选的模型（连同推理档位）记在 cache/env-studio/assistant.json 里，不进 Git，也不动配置里的默认模型：
新建会话时沿用它，没选过时才用配置里的默认模型（见 proxy.py 的 with_default_model）。
例：用户把一个对话换成另一个模型、档位选了更高的一档之后，新开的对话也是这个模型和这一档；
    配置里删掉这个模型之后，新对话回到配置里的默认模型。
"""
import json
import os
import re

from fastapi import APIRouter
from pydantic import BaseModel

from ..platform import errors, project
from . import process

router = APIRouter(prefix='/api/assistant')

#: OpenCode 的默认值：自动压缩开启，余量是窗口的 15%，压缩时保留最近 1.5 万 tokens。
DEFAULTS = {'auto': True, 'buffer': '15%', 'keep_tokens': 15_000}
#: 余量写成百分数时的样子：1% 到 99%，可以带小数。
PERCENT = re.compile(r'^([1-9]\d?(\.\d+)?)%$')
#: 每一项的取值规则：说明文字和判断函数。
RULES = {
    'auto': ('布尔值', lambda value: isinstance(value, bool)),
    'buffer': ('1% 到 99% 的百分数或非负整数（tokens 数）',
               lambda value: (isinstance(value, str) and PERCENT.match(value) is not None) or (type(value) is int and value >= 0)),
    'keep_tokens': ('非负整数（tokens 数）', lambda value: type(value) is int and value >= 0),
}
#: 用户上次在对话里选的模型记在这个文件里：{"model": {"providerID": …, "id": …, "variant": …}}。
CHOICE = project.CACHE / 'assistant.json'


def settings(config=None):
    """当前生效的三项自动压缩设置；config 省略时读 env_studio/opencode.json（读不出时抛 ModelUnavailable，503）。

    例：文件里写的是 "compaction": {"keep": {"tokens": 24000}} 时返回 {'auto': True, 'buffer': '15%', 'keep_tokens': 24000}。
    """
    declared = (process.configuration() if config is None else config).get('compaction')
    declared = declared if isinstance(declared, dict) else {}
    keep = declared.get('keep')
    return {
        'auto': declared.get('auto', DEFAULTS['auto']), 'buffer': declared.get('buffer', DEFAULTS['buffer']),
        'keep_tokens': keep.get('tokens', DEFAULTS['keep_tokens']) if isinstance(keep, dict) else DEFAULTS['keep_tokens'],
    }


def save(changes):
    """保存用户改的项（changes 的键只能是 DEFAULTS 里的三项），然后让托管的服务按新配置重启。

    例：save({'auto': False}) 之后文件里多了 "compaction": {"auto": false}，下一次请求时服务带着它重启。
    抛错：
    - StudioError（400）：出现了不认识的设置项；
    - Invalid（422）：取值不合法（见 RULES）；
    - Conflict（409）：有对话正在执行或等待确认。这时重启服务会打断它，所以什么都不写。
    """
    if unknown := sorted(set(changes) - set(DEFAULTS)):
        raise errors.StudioError('未知的设置项：' + '、'.join(unknown))
    for name, value in changes.items():
        if not RULES[name][1](value):
            raise errors.Invalid(f'{name} 应为{RULES[name][0]}。')
    check_idle()
    config = process.configuration()
    declared = dict(config['compaction']) if isinstance(config.get('compaction'), dict) else {}
    keep = dict(declared.get('keep')) if isinstance(declared.get('keep'), dict) else {}
    for name, value in changes.items():
        if name == 'keep_tokens':
            keep['tokens'] = value
        else:
            declared[name] = value
    if keep:
        declared['keep'] = keep
    config['compaction'] = declared
    store(config)
    return settings(config)


def window(model, context):
    """把一个模型的上下文窗口（tokens）写进它的声明（provider.<名字>.models.<模型>.limit.context），然后让托管的服务按新配置重启。

    model 是 <provider>/<模型>，就是配置里 model 一项的写法（不带档位）。
    窗口必须大于压缩时保留的 tokens 数：保留的最近对话比窗口还大时，压完立刻又超过窗口。
    抛错：
    - Invalid（422）：窗口不是整数，或者不大于压缩时保留的 tokens 数；
    - NotFound（404）：配置里没有这个名字的模型；
    - Conflict（409）：有对话正在执行或等待确认。这时重启服务会打断它，所以什么都不写。
    """
    config = process.configuration()
    keep_tokens = settings(config)['keep_tokens']
    if type(context) is not int or context <= keep_tokens:
        raise errors.Invalid(f'上下文窗口应是大于 {keep_tokens} 的整数（tokens 数）：压缩时原样保留的最近对话不能比窗口还大。')
    provider, _, name = model.partition('/')
    providers = config.get('provider')
    entry = providers.get(provider) if isinstance(providers, dict) else None
    models = entry.get('models') if isinstance(entry, dict) else None
    declared = models.get(name) if isinstance(models, dict) else None
    if not isinstance(declared, dict):
        # 配置里没有这个模型的声明：只有服务内置的服务可以这样（process.declares），给它补一条只写着窗口的声明，其余仍由服务的清单给出。
        if process.declares(config, provider) or provider not in config.get('enabled_providers', []):
            raise errors.NotFound('配置里没有这个模型：' + model)
        entry = providers[provider] if isinstance(providers.get(provider), dict) else providers.setdefault(provider, {})
        models = entry['models'] if isinstance(entry.get('models'), dict) else entry.setdefault('models', {})
        declared = models[name] = {}
    check_idle()
    limit = dict(declared['limit']) if isinstance(declared.get('limit'), dict) else {}
    limit['context'] = context
    declared['limit'] = limit
    store(config)
    return {'model': model, 'context': context}


def last_model():
    """用户最近一次在对话里选的模型，新建会话时用它；没选过、文件读不出来、配置里已经没有这个模型或它的服务时是 None。

    例：CHOICE 里是 {"model": {"providerID": "baseline", "id": "solver", "variant": "low"}} 时返回这个 model；
      配置里删掉 baseline 这个 provider 之后返回 None，新会话回到配置里的默认模型。
    模型所在的服务要在 enabled_providers 里。要自己声明模型的通道（自定义接口，见 process.declares）还要求这个模型在声明里；
    模型来自服务清单的内置服务（/connect 连上的）不逐个声明，服务启用着就算有。
    """
    try:
        model = json.loads(CHOICE.read_text(encoding='utf-8'))['model']
        config = process.configuration()
        entry = config['provider'].get(model['providerID'])
        enabled = model['providerID'] in config['enabled_providers']
    except (OSError, ValueError, KeyError, TypeError, errors.StudioError):
        return None
    declared = entry.get('models') if isinstance(entry, dict) else None
    # 要自己声明模型的通道里得有这个模型（process.declares）；服务内置的服务启用着就算有。
    known = not process.declares(config, model['providerID']) or (isinstance(declared, dict) and model['id'] in declared)
    return model if isinstance(model, dict) and enabled and known else None


def remember(model):
    """记住用户在对话里选的模型（就是改会话模型的请求里那个 model），之后新建的会话都沿用它（见 last_model）。"""
    CHOICE.parent.mkdir(parents=True, exist_ok=True)
    temporary = CHOICE.with_name(CHOICE.name + '.tmp')
    temporary.write_text(json.dumps({'model': model}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, CHOICE)


def check_idle():
    """有对话正在执行或等待确认时抛 Conflict（409）：要重启服务的保存（这里的两类，和 /connect 的连接、移除）会打断它们。"""
    if process.SERVER.busy():
        raise errors.Conflict('有对话正在回复或等待确认，等它结束后再保存。')


def write(config):
    """把整份配置写回 env_studio/opencode.json（先写临时文件再替换），不动正在运行的服务。

    只改默认模型时用它就够：新会话的模型由 proxy.py 在请求里补上，不必为此重启服务；服务下次启动时自然用新的默认值。
    """
    path = project.ROOT / process.CONFIG
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def store(config):
    """写回整份配置（见 write），再让托管的服务按新配置重启。opencode/connect.py 连接和移除服务时也用它。"""
    write(config)
    process.SERVER.stop()


class Compaction(BaseModel):
    """保存请求：只带要改的项，没带的不动。"""
    auto: bool | None = None
    buffer: str | int | None = None
    keep_tokens: int | None = None


class ContextWindow(BaseModel):
    """窗口设置请求：model 是 <provider>/<模型>（配置里的名字），context 是窗口大小（tokens）。"""
    model: str
    context: int


@router.get('/compaction')
def read_compaction():
    """当前的自动压缩设置（见 settings）。"""
    return settings()


@router.post('/compaction')
def write_compaction(body: Compaction):
    """保存自动压缩设置（见 save）；响应是保存后的设置。"""
    return save(body.model_dump(exclude_none=True))


@router.post('/context')
def write_context(body: ContextWindow):
    """保存一个模型的上下文窗口（见 window）；响应是 {"model": <provider>/<模型>, "context": 窗口大小}。"""
    return window(body.model, body.context)
