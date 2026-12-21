"""助手面板的两份状态，记在服务器上：每个范围的权限模式，和每段对话"已看过"的时刻。

权限模式（access）：面板上的"完全访问"开关，每个范围一份（一道题，或总览）。
打开后这个范围里新建的会话带上全部放行的规则（features/conversation.ts 的 FULL_ACCESS），助手改文件、执行命令、联网都不再逐项确认。
原来它记在浏览器里：在这个浏览器里关掉的完全访问，换一个浏览器打开同一道题还开着。

已看过（seen）：标题栏"运行时"面板只提醒"运行结束了但用户还没看过回复"的对话（conversation.ts 的 runtimeOf）。
ids 记着每段对话最近一次被看到时执行结束的时刻；before 是第一次使用运行时面板的时刻，这之前就有了的对话都算看过，不必把历史对话补看一遍。

记在 cache/env-studio/access.json（{<范围>: "full" 或 "ask"}）和 seen.json（{"before": <时刻>, "ids": {<对话编号>: <时刻>}}）里，不进 Git。
例：access.json 是 {"<评测>/<题号>": "full"} 时，打开这道题的助手是"完全访问"，其它范围和总览仍是逐项确认。

使用者是前端（Assistant.tsx、conversation.ts）和 main.py（挂载 router）。
"""
import asyncio
import re
import time

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..platform import errors, project
from ..platform.keep import Keep

router = APIRouter(prefix='/api/assistant')

#: 每个范围的权限模式：{"full"（完全访问）, "ask"（逐项确认）}。
ACCESS = Keep(project.CACHE / 'access.json', {})
#: 已看过的记录：before 是第一次使用的时刻（毫秒），ids 是对话编号 → 看的时候它最近一次执行结束的时刻。
SEEN = Keep(project.CACHE / 'seen.json', {'before': 0, 'ids': {}})
#: 范围：题包键（<评测>/<题号>）或总览的标记，它会成为 access.json 里的键。
SCOPE = re.compile(r'^[A-Za-z0-9._/-]{1,300}$')
#: 对话编号在服务里的样子（例：ses_d766f3697ffey8o6JdeCsMFgrH）。
SESSION = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
MODES = ('full', 'ask')


def access_of(scope):
    """一个范围记着的权限模式：'full'、'ask'，没记过时是 None。
    抛错：Invalid（422）——范围的写法不对。
    """
    if not SCOPE.match(scope):
        raise errors.Invalid('范围不合法。')
    return ACCESS.load().get(scope)


def set_access(scope, access):
    """记下一个范围的权限模式，返回它；access 是 None 时删掉这个范围的记录（回到"没记过"），返回 None。
    抛错：Invalid（422）——范围或模式的写法不对。
    """
    if not SCOPE.match(scope):
        raise errors.Invalid('范围不合法。')
    if access is not None and access not in MODES:
        raise errors.Invalid('权限模式不合法。')
    kept = dict(ACCESS.load())
    if access is None:
        kept.pop(scope, None)
    else:
        kept[scope] = access
    ACCESS.save(kept)
    return access


def seen():
    """已看过的记录。第一次使用时把此刻记成 before，文件里还没有它时补上。"""
    record = SEEN.load()
    if not record.get('before'):
        record = {'before': int(time.time() * 1000), 'ids': record.get('ids') or {}}
        SEEN.save(record)
    return record


def mark(session, settled, before=None):
    """记下一段对话已经看过：settled 是看的时候它最近一次执行结束的时刻，比原来记着的早时不改。
    before 给了时（把以前记在浏览器里的记录搬过来）分界线取两边更早的那个。
    session 是 None 时只改分界线。
    抛错：Invalid（422）——对话编号的写法不对，或者什么都没带。
    """
    if session is None and before is None:
        raise errors.Invalid('请给出对话编号或者分界线。')
    if session is not None and not SESSION.match(session):
        raise errors.Invalid('会话编号不合法。')
    record = seen()
    if session is not None:
        record['ids'][session] = max(record['ids'].get(session, 0), settled)
    if before and before < record['before']:
        record['before'] = before
    SEEN.save(record)
    return record


class Scope(BaseModel):
    """改一个范围的权限模式的请求：access 是 "full"、"ask"，或者 null（删掉这个范围的记录）。"""
    scope: str
    access: str | None


class Mark(BaseModel):
    """记下"已经看过"的请求：session 和 time 是一段对话和看的时候它最近一次执行结束的时刻（毫秒）；
    before 是把以前记在浏览器里的记录搬过来时分界线的时刻（毫秒）。至少带一样。
    """
    session: str | None = None
    time: float = 0
    before: float | None = None


@router.get('/access')
async def read_access(scope: str):
    """一个范围记着的权限模式：{"access": "full" | "ask" | null}，null 表示还没记过。"""
    return {'access': await asyncio.to_thread(access_of, scope)}


@router.post('/access')
async def write_access(body: Scope):
    """记下一个范围的权限模式（见 set_access）；响应同 GET。"""
    return {'access': await asyncio.to_thread(set_access, body.scope, body.access)}


@router.get('/seen')
async def read_seen():
    """已看过的记录：{"before": <时刻>, "ids": {<对话编号>: <时刻>}}。"""
    return await asyncio.to_thread(seen)


@router.post('/seen')
async def write_seen(body: Mark):
    """记下一段对话已经看过，或者把分界线提前（见 mark）；响应同 GET。"""
    return await asyncio.to_thread(mark, body.session, body.time, body.before)
