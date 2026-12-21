"""题目的星标（收藏）：用户在环境编辑器的目录里给哪些题包标了星，记在服务器上。

星标是用户自己的标记：目录里"仅看收藏"靠它筛选。
原来它记在浏览器里，换一个浏览器打开，收藏就没了；现在记在 cache/env-studio/stars.json 里（不进 Git）。
例：["<评测>/<题号>", "<评测>/<题号>"] 是收藏了的两个题包，键的写法同目录里的 keyOf。

使用者是前端（Explorer.tsx 挂载时取，点星时写整份清单）和 main.py（挂载 router）。
"""
import asyncio

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..platform import errors, project
from ..platform.keep import Keep

router = APIRouter(prefix='/api')

#: 全部星标记在这个文件里：一个题包键的数组。
STARS = Keep(project.CACHE / 'stars.json', [])
#: 一个题包键最长这么多字符（评测标识、斜杠、题号）。
LIMIT = 400


class Stars(BaseModel):
    """保存请求：整份清单。"""
    stars: list[str] = Field(max_length=5000)


def replace(stars):
    """换上整份星标清单：每项是题包键，重复的只留一个，顺序不变；返回换上的清单。
    抛错：Invalid（422）——有空的或者过长的键。
    """
    if any(not key or len(key) > LIMIT for key in stars):
        raise errors.Invalid('题包键不合法。')
    unique = list(dict.fromkeys(stars))
    STARS.save(unique)
    return unique


@router.get('/stars')
async def read():
    """全部星标：{"stars": [题包键, …]}。"""
    return {'stars': await asyncio.to_thread(STARS.load)}


@router.post('/stars')
async def write(body: Stars):
    """换上整份星标清单（见 replace）；响应同 GET。"""
    return {'stars': await asyncio.to_thread(replace, body.stars)}
