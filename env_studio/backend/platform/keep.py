"""一份记在磁盘上的 JSON 数据：cache/env-studio/ 下的一个文件，给"原来记在浏览器里、现在记在服务器上"的那几份界面数据用。

读一次之后留在内存里，之后的读不再碰文件；写是原子替换（tools/records.py 的 write_json）。
例：Keep(project.CACHE / 'stars.json', []) 是题目的星标清单；load() 在文件不存在、不是合法 JSON 时返回 []，save(['a/b']) 之后文件里是 ["a/b"]。

empty 是"什么都没有"时的样子，也用来检查文件里读出来的东西对不对：类型和它不一样的（例：读出来是字典而 empty 是列表）一律当作没有数据。
使用者是 workspace/stars.py、workspace/drafts.py 和 assistant/panel.py。
"""
import copy
from pathlib import Path
from typing import Any

from tools.records import read_json, write_json


class Keep:
    """一份记在磁盘上的 JSON 数据；file 是它的文件，empty 是没有数据时的样子。"""

    def __init__(self, file: Path, empty: Any):
        self.file = file
        self.empty = empty
        #: 内存里的那一份；None 表示还没有从文件里读过。
        self.loaded: Any = None

    def load(self) -> Any:
        """全部数据：第一次调用时读文件，之后用内存里的那一份。"""
        if self.loaded is None:
            try:
                loaded = read_json(self.file)
            except (OSError, ValueError):
                loaded = None
            # 每次给一份新的空数据，调用方改了它也不会改到 empty 本身。
            self.loaded = loaded if type(loaded) is type(self.empty) else copy.deepcopy(self.empty)
        return self.loaded

    def save(self, value: Any) -> None:
        """把数据写回文件，同时换成内存里的那一份。先写文件再换内存：写失败时内存里还是原来那一份，和文件保持一致。"""
        self.file.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.file, value)
        self.loaded = value
