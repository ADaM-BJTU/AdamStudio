"""确认卡片的处理结果：用户对助手对话里的一张卡片做了什么，记在服务器上。

卡片存在对话里：助手调用 adam_* 工具时，工具结果里带着给界面的卡片（metadata.studio），对话存在模型服务里。
用户怎么处理它的——参数提议是接受、拒绝还是又撤销了，操作卡片确认之后得到的回执和启动的批次——原来只记在处理它的那个浏览器里：
换一个浏览器打开同一段对话，这张卡又是没处理过的样子，再点一次"确认启动"就多跑一批。
所以处理结果也记在服务器上，按那次工具调用的编号记：一次工具调用只留下一张卡片，它的编号在服务里是唯一的。

记在 cache/env-studio/cards.json 里（不进 Git），Studio 重启后还在。
例：
    {"prt_1": {"session": "ses_1", "receipt": "已提交评测",
               "batch": {"id": "batch-20261218T232858-967be130", "benchmark": "<评测>"}, "time": 1790000000}}
表示 ses_1 这个对话里 prt_1 这次调用留下的评测卡片已经确认，启动的是这一个批次；
    {"prt_2": {"session": "ses_1", "status": "accepted", "time": 1790000001}}
表示 prt_2 这次调用留下的参数提议已经被接受。

一条处理结果有三样：status（参数提议的处理结果）、receipt（回执的一句话）和 batch（回执指向的批次），至少有一样；
三样都没有时这条记录就删掉（例：参数提议被"重新打开"）。
对话删掉时它的记录一并删掉（forget），记录里带着 session 就是为了这一步。

使用者是前端（Assistant.tsx 处理一张卡片就写一条）和 main.py（挂载 router）。
"""
import asyncio
import re
import time
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from tools.records import read_json, write_json

from ..platform import errors, project

router = APIRouter(prefix='/api/assistant')

#: 全部处理结果记在这个文件里（不进 Git）。
FILE = project.CACHE / 'cards.json'
#: 对话编号在服务里的样子（例：ses_d766f3697ffey8o6JdeCsMFgrH）。
SESSION = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
#: 工具调用编号的样子（例：prt_d7vM6yoR5TsfL9Yn8QikbZJ）：它是记录的键，所以先过一道白名单。
PART = re.compile(r'^[A-Za-z0-9_-]{1,120}$')
#: 一条处理结果里的三样（time 和 session 是记录自己的信息，不算）。
FIELDS = ('status', 'receipt', 'batch')

# 内存里的那一份；None 表示还没有从文件里读过。
_loaded: dict | None = None


def load():
    """全部处理结果：第一次调用时读文件，之后用内存里的那一份。文件读不出来或是别的东西时当作没有记录。"""
    global _loaded
    if _loaded is None:
        try:
            _loaded = read_json(FILE)
        except (OSError, ValueError):
            _loaded = {}
        if not isinstance(_loaded, dict):
            _loaded = {}
    return _loaded


def save(cards):
    """把全部处理结果写回文件，同时换成内存里的那一份。先写文件再换内存：写失败时内存里还是原来那一份，和文件保持一致。"""
    FILE.parent.mkdir(parents=True, exist_ok=True)
    write_json(FILE, cards)
    global _loaded
    _loaded = cards


def record(part, session, changes):
    """记下一张卡片的处理结果，返回它现在的样子（只有 FIELDS 里的三样；记录已经删掉时是空字典）。

    changes 的键是 FIELDS 里的名字：值是 None 表示清掉这一项，否则改成这个值。
    session 给了时记在这条记录里；不给时原来记着的 session 留着不动。
    三样都不剩时整条记录删掉。
    例：record('prt_1', 'ses_1', {'receipt': '已提交评测', 'batch': {'id': 'batch-1', 'benchmark': 'bench-a'}}) 之后文件里有
        {"prt_1": {"receipt": "已提交评测", "batch": {...}, "session": "ses_1", "time": <此刻>}}；
        再调 record('prt_1', None, {'receipt': None, 'batch': None}) 这条记录就没了。
    抛错：
    - Invalid（422）：卡片编号或对话编号的写法不对。
    """
    if not PART.match(part):
        raise errors.Invalid('卡片编号不合法。')
    if session is not None and not SESSION.match(session):
        raise errors.Invalid('会话编号不合法。')
    cards = dict(load())
    state = {name: value for name, value in (cards.get(part) or {}).items() if name != 'time'}
    for name in FIELDS:
        if name not in changes:
            continue
        if changes[name] is None:
            state.pop(name, None)
        else:
            state[name] = changes[name]
    if session:
        state['session'] = session
    if any(name in state for name in FIELDS):
        cards[part] = dict(state, time=int(time.time()))
    else:
        cards.pop(part, None)
    save(cards)
    return {name: state[name] for name in FIELDS if name in state}


def forget(session):
    """删掉一段对话里全部卡片的处理结果（用户删掉了这段对话）。"""
    if not SESSION.match(session):
        raise errors.Invalid('会话编号不合法。')
    save({part: state for part, state in load().items() if state.get('session') != session})


class Batch(BaseModel):
    """回执指向的批次：id 是批次编号，benchmark 是它所属的评测。"""
    id: str = Field(min_length=1, max_length=200)
    benchmark: str = Field(min_length=1, max_length=200)


class Change(BaseModel):
    """写一条处理结果的请求。没带的项不动，带成 null 的项清掉；三项都没有带时只是记下 session。"""
    part: str
    session: str | None = None
    status: Literal['accepted', 'rejected', 'undone'] | None = None
    receipt: str | None = Field(None, max_length=200)
    batch: Batch | None = None


class Session(BaseModel):
    """删掉一段对话的全部处理结果时带的那段对话。"""
    session: str


@router.get('/cards')
async def read():
    """全部处理结果：{<工具调用编号>: {status?, receipt?, batch?, session?, time}}。"""
    return await asyncio.to_thread(lambda: dict(load()))


@router.post('/cards')
async def write(body: Change):
    """记下（改写或清掉）一张卡片的处理结果（见 record）；响应是它现在的样子。"""
    # batch 在请求体里是模型对象，落盘前换成普通的字典。
    changes = {name: (body.batch.model_dump() if name == 'batch' else getattr(body, name)) for name in FIELDS if name in body.model_fields_set}
    return await asyncio.to_thread(record, body.part, body.session, changes)


@router.post('/cards/forget')
async def clear(body: Session):
    """删掉一段对话里全部卡片的处理结果（见 forget）。"""
    await asyncio.to_thread(forget, body.session)
    return {'ok': True}
