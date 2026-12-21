"""评测通知：评测启动后盯着它，在"已启动、已过半、已结束"三个时刻告诉 adam 助手的对话，助手据此向用户报告。

用户在卡片上或评测中心里启动一个批次之后，前端调 POST /api/assistant/watch 登记一条监视：哪个对话盯哪个批次。
之后 Studio 的后台循环（poll）每隔几秒读一次批次的状态（evaluation.center.batch），到点就向那个对话发一条带【评测通知】的消息：
- 已启动：登记时立刻发；
- 已过半：有效成绩的试次数第一次达到计划的一半，只发一次；
- 已结束：批次的状态离开 running 和 stopping，发完就删掉这条监视。
助手收到通知后怎么回答，写在项目根 .opencode/agents/studio.md 的"评测的生命周期"里。

消息经 opencode/client.py 的 notify() 发给托管的服务，和用户发的消息一样是对话里的一轮；
前端按消息带的 metadata.studio.notice 把它画成通知，不画成用户的话。

监视记在 cache/env-studio/watches.json 里，Studio 重启后接着盯。
例：[{"session": "ses_1", "batch": "batch-20261214T114354-46290472", "benchmark": "<评测>", "sent": ["started"]}]
    表示"已启动"已经发给 ses_1 这个对话，过半和结束还没发。

使用者是 main.py（挂载 router、启动 poll）。
"""
import asyncio
import re
import sys
import time

from fastapi import APIRouter
from pydantic import BaseModel

from tools.records import identifier, read_json, write_json

from ..evaluation import center
from ..opencode import client
from ..platform import errors, project
from . import agent

router = APIRouter(prefix='/api/assistant')

#: 全部监视记在这个文件里（不进 Git）。
FILE = project.CACHE / 'watches.json'
#: 后台循环两次检查之间的秒数。
INTERVAL = 10
#: 三种通知，按先后。
STAGES = ('started', 'half', 'finished')
#: 对话编号在服务里的样子（例：ses_d766f3697ffey8o6JdeCsMFgrH）；它会拼进接口的路径，所以先过一道白名单。
SESSION = re.compile(r'^[A-Za-z0-9_-]{1,80}$')

# 内存里的那一份监视；None 表示还没有从文件里读过。
_loaded: list | None = None


def load():
    """全部监视：第一次调用时读文件，之后用内存里的那一份。文件读不出来或是别的东西时当作没有监视。"""
    global _loaded
    if _loaded is None:
        try:
            _loaded = read_json(FILE)
        except (OSError, ValueError):
            _loaded = []
        if not isinstance(_loaded, list):
            _loaded = []
    return _loaded


def save(watches):
    """把全部监视写回文件，同时换成内存里的那一份。"""
    global _loaded
    _loaded = watches
    FILE.parent.mkdir(parents=True, exist_ok=True)
    write_json(FILE, watches)


def due(sent, head):
    """按批次的现状，一条监视接下来该发哪些通知，按先后排好。sent 是已经发过的，head 是 agent.headline() 的要点。

    批次还在运行时：started 没发就随时可以发；half 要等有效成绩的试次过半。
    批次已经结束时只发 finished（这时再补"已启动"没有意义）。
    例：sent 是 ['started']、批次在运行、有效成绩 6 次而计划 16 次时是 []；到 8 次时是 ['half']；
      之后状态变成 completed 时是 ['finished']；finished 也发过之后是 []。
    """
    if head['state'] not in ('running', 'stopping'):
        return ['finished'] if 'finished' not in sent else []
    if 'started' not in sent:
        return ['started']
    if 'half' not in sent and head['total'] and head['scored'] * 2 >= head['total']:
        return ['half']
    return []


def message(stage, head):
    """给模型的通知正文，开头都是【评测通知】。head 是 agent.headline() 的要点。"""
    where = f"批次 {head['id']}（{head['name']}，共 {head['total']} 次）"
    score = f"已出成绩 {head['scored']} / {head['total']} 次，通过 {head['passed']}"
    if stage == 'started':
        return (f'【评测通知】评测已启动：{where}。它要运行一段时间，过半和结束时系统会再通知你，现在不用等它。'
                '请用一两句话告诉用户评测已经启动；要报当前进度就调用 adam_get_results（给出 batch）。')
    if stage == 'half':
        return f'【评测通知】评测已过半：{where}，{score}。用一句话告诉用户进度，不用展开分析；结束时系统会再通知你。'
    return (f"【评测通知】评测已结束：{where}，状态是{head['state_label']}，{score}。"
            '请调用 adam_get_results（给出 batch）读取成绩，按题目说明通过、失败、超时和出错的情况，给出结论。')


def notice(stage, head):
    """通知带的 metadata.studio.notice：前端据此把这一轮画成通知卡。"""
    return dict(kind='evaluation', stage=stage, batch=head['id'], benchmark=head['benchmark'], name=head['name'],
                state=head['state'], state_label=head['state_label'], total=head['total'], scored=head['scored'], passed=head['passed'])


def tick(watches):
    """检查每一条监视，把到点的通知发出去，返回还要继续盯的那些。

    发不出去（模型服务暂时不可用）时这条监视原样留着，下一轮再试；
    批次或对话已经不存在时（NotFound）删掉这条监视，不再盯。
    """
    kept = []
    for watch in watches:
        try:
            head = agent.headline(center.batch(watch['benchmark'], watch['batch']))
            for stage in due(watch['sent'], head):
                client.notify(watch['session'], message(stage, head), notice(stage, head))
                watch['sent'].append(stage)
            if 'finished' not in watch['sent']:
                kept.append(watch)
        except errors.NotFound:
            continue
        except errors.StudioError:
            kept.append(watch)
    return kept


def register(session, batch, benchmark):
    """登记一条监视并立刻发"已启动"的通知，返回这条监视。同一个对话盯同一个批次只登记一次。

    抛错：
    - Invalid（422）：对话编号的写法不对；
    - NotFound（404）：批次不存在；
    - ModelUnavailable（503）：通知发不出去。这时监视照样登记着，后台循环会接着试。
    """
    if not SESSION.match(session):
        raise errors.Invalid('会话编号不合法。')
    identifier(batch)
    identifier(benchmark)
    head = agent.headline(center.batch(benchmark, batch))
    watches = load()
    watch = next((w for w in watches if (w['session'], w['batch']) == (session, batch)), None)
    if watch is None:
        watch = dict(session=session, batch=batch, benchmark=benchmark, sent=[], created=int(time.time()))
        watches.append(watch)
    if 'started' not in watch['sent'] and head['state'] in ('running', 'stopping'):
        try:
            client.notify(session, message('started', head), notice('started', head))
            watch['sent'].append('started')
        except errors.NotFound:
            watches.remove(watch)
            raise
        except errors.StudioError:
            pass
    save(watches)
    return watch


def forget(session, batch):
    """不再盯这个对话的这个批次（例如用户删掉了这段对话）。"""
    save([w for w in load() if (w['session'], w['batch']) != (session, batch)])


def check():
    """后台循环的一轮：检查全部监视并写回文件。出错只写到标准错误，循环不因此退出。"""
    try:
        if load():
            save(tick(load()))
    except Exception as exc:
        print(f'评测通知检查失败：{exc}', file=sys.stderr, flush=True)


async def poll():
    """后台循环： Studio 启动后一直运行，每 INTERVAL 秒检查一次全部监视；Studio 退出时由 main.py 取消。"""
    while True:
        await asyncio.to_thread(check)
        await asyncio.sleep(INTERVAL)


class Watch(BaseModel):
    """登记或取消一条监视的请求：session 是对话编号，batch 和 benchmark 定位一个批次（批次按所属评测定位）。"""
    session: str
    batch: str
    benchmark: str


@router.post('/watch', status_code=202)
async def watch(body: Watch):
    """登记一条监视（见 register）；响应是这条监视。发通知要连模型服务，放到线程里，不挡事件循环。"""
    return await asyncio.to_thread(register, body.session, body.batch, body.benchmark)


@router.delete('/watch')
async def unwatch(body: Watch):
    """取消一条监视（见 forget）。"""
    await asyncio.to_thread(forget, body.session, body.batch)
    return {'ok': True}
