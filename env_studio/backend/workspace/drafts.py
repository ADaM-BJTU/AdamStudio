"""题包的草稿：一道题当前的参数、每项改动的来源、锁定的参数和作为基线的分支，记在服务器上。

草稿是环境编辑器的工作状态（前端 stores/draftStore.ts）：用户调了参数、还没保存成分支时的那一份。
每次提交前端都把整份快照写到这里，打开这道题时再取回来。
原来它记在浏览器里：换一个浏览器或换一台机器，打开同一道题看到的是原题默认值，在别处对这道题的草稿做过的修改也看不到。
现在记在 cache/env-studio/drafts/<评测>/<题号>.json 里（不进 Git），一道题一个文件：

    {"version": <清单版本>, "time": <保存的时刻>,
     "draft": {"params": {...}, "base": {...}, "parent": null, "sources": {...}, "locked": [...]}}

快照的字段见 draftStore.ts 的说明。
清单版本随草稿一起记：题目的参数声明改过之后旧草稿里可能有已经不存在的参数，前端拿它和当前声明对一遍，对不上就不用；下一次提交覆盖成新版本的。

使用者是前端（App.tsx 打开题包时取，draftStore.ts 每次提交时写）和 main.py（挂载 router）。
"""
import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from tools.records import identifier, read_json, write_json

from ..platform import errors, project

router = APIRouter(prefix='/api/drafts')

#: 一份快照写出来最长这么多字符；参数的取值都是短的标量，正常远到不了。
LIMIT = 256_000


class Snapshot(BaseModel):
    """草稿快照。params 是当前参数，base 是基线（原题默认值或某个分支）的参数，parent 是基线分支的编号，
    sources 是各参数改动的来源（manual、ai、preset），locked 是锁定的参数。
    """
    model_config = ConfigDict(extra='forbid')
    params: dict[str, Any]
    base: dict[str, Any]
    parent: str | None = Field(None, max_length=200)
    sources: dict[str, str]
    locked: list[str] = Field(max_length=500)


class Saved(BaseModel):
    """保存请求：version 是题目清单的版本，draft 是快照。"""
    version: str = Field(min_length=1, max_length=200)
    draft: Snapshot


def path(benchmark, task_id):
    """这道题的草稿文件：cache/env-studio/drafts/<评测>/<题号>.json。评测和题号会拼进路径，先过一道白名单。"""
    identifier(benchmark)
    identifier(task_id)
    return project.CACHE / 'drafts' / benchmark / f'{task_id}.json'


def load(benchmark, task_id):
    """这道题保存过的草稿：{"version": …, "draft": {…}, "time": …}。没保存过（文件不存在或读不出来）时三项都是 None。

    没保存过是常态（第一次打开一道题），所以不用 404：浏览器会把它当资源加载失败记在控制台里。
    """
    try:
        return read_json(path(benchmark, task_id))
    except (OSError, ValueError):
        return {'version': None, 'draft': None, 'time': None}


def save(benchmark, task_id, saved: Saved):
    """保存这道题的草稿，覆盖原来的那份。
    抛错：Invalid（422）——快照写出来超过 LIMIT 个字符。
    """
    draft = saved.draft.model_dump()
    if len(json.dumps(draft, ensure_ascii=False)) > LIMIT:
        raise errors.Invalid('草稿太大，保存不了。')
    target = path(benchmark, task_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json(target, dict(version=saved.version, draft=draft, time=int(time.time())))


@router.get('/{benchmark}/{task_id}')
async def read(benchmark: str, task_id: str):
    """这道题保存过的草稿（见 load）；没保存过时 draft 是 null。"""
    return await asyncio.to_thread(load, benchmark, task_id)


@router.post('/{benchmark}/{task_id}')
async def write(benchmark: str, task_id: str, body: Saved):
    """保存这道题的草稿（见 save）。"""
    await asyncio.to_thread(save, benchmark, task_id, body)
    return {'ok': True}
