"""项目的执行框架登记表：按名字取一个框架的声明（profile()）和它的上游代码位置（upstream()）。

"执行框架"（harness）指驱动智能体做题的框架。
目前有四个，各占一个子目录，目录名登记在 ORDERED 里：

    rrsi/        RRSI · Terminus-2，代码是 registry/ 下登记过的快照，没有固定的 upstream/ 目录
    deepseek/    DeepSeek Harness，上游工程在 harnesses/deepseek/upstream/
    codex/       Codex ACP，上游是 harnesses/codex/upstream/ 里的 npm 安装
    opencode/    OpenCode，上游源码在 harnesses/opencode/upstream/，可执行文件在 bin/

每个子目录的 profile.py 导出一个 Harness（字段见 contract.py）。
评测在自己的运行声明里引用它：Terminal-Bench 的 run_profiles()（env_interface/adapters/terminal_bench/profiles.py）用 profile('rrsi').harness 取写入运行记录的标识、用 .label 取展示名。
未登记的名字在 profile() 和 upstream() 里直接报 ValueError。

登记表在服务运行中也跟着磁盘走：profile() 和 registered() 每次先看本文件改没改，改了就重新读 ORDERED，
所以接入一个新框架（写 harnesses/<名字>/、在 ORDERED 里加一行）不用重启进程。
已经导入过的框架，它的 profile.py 改了要重启才生效。
"""
import ast
from importlib import import_module
from pathlib import Path

from .contract import Harness

#: 已登记的框架目录名。
ORDERED = ("rrsi", "deepseek", "codex", "opencode")

#: 上一次从磁盘读到的 ORDERED，和读它时本文件的标记（修改时间、大小）；文件没改就不再解析。
_read: dict[str, object] = {"stamp": None, "names": ORDERED}

__all__ = ["Harness", "ORDERED", "registered", "profile", "upstream"]


def registered() -> tuple[str, ...]:
    """磁盘上此刻的登记表，按文件里的先后；本文件改过就重新读一遍，没改用上一次读到的。

    文件这会儿解析不了（正在改、有语法错误）时返回上一次读到的。
    例：ORDERED 里刚加上 "frame" 一行并存盘，下一次调用返回的元组末尾就是 "frame"。
    """
    file = Path(__file__)
    try:
        info = file.stat()
    except OSError:
        return tuple(_read["names"])
    stamp = (info.st_mtime_ns, info.st_size)
    if _read["stamp"] != stamp:
        try:
            tree = ast.parse(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return tuple(_read["names"])
        names = tuple(item.value for node in tree.body
                      if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ORDERED" for t in node.targets)
                      and isinstance(node.value, ast.Tuple)
                      for item in node.value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str))
        # 一项都没读出来说明文件正改到一半：保持上一次读到的。
        if names:
            _read.update(stamp=stamp, names=names)
    return tuple(_read["names"])


def profile(name: str) -> Harness:
    """按目录名取框架声明，即 harnesses/<name>/profile.py 导出的 PROFILE。

    例：profile('opencode') 返回 Harness(harness='opencode', label='OpenCode', root=<项目根>/harnesses/opencode/upstream)。

    name 不在登记表里时抛 ValueError，不去导入任何模块。
    例：profile('claude') 报 "未登记的执行框架：claude（已登记：rrsi、deepseek、codex、opencode）"。
    先查登记表再拼模块路径，所以调用方传来的名字只会落到登记过的目录上。
    """
    names = registered()
    if name not in names:
        raise ValueError(f"未登记的执行框架：{name}（已登记：{'、'.join(names)}）")
    return import_module(f"{__package__}.{name}.profile").PROFILE


def upstream(name: str) -> Path:
    """框架上游代码的根目录，就是声明里的 root；声明时没有给 root 的框架抛 ValueError。

    例：upstream('opencode') 是 <项目根>/harnesses/opencode/upstream。

    RRSI 没有固定的上游目录，它的代码按版本登记在 harnesses/rrsi/registry/ 下，所以 upstream('rrsi') 报 "rrsi 没有上游代码目录"；要定位它的某个版本，
      用 harnesses.rrsi.profile.resolve()。
    名字未登记时先在 profile() 里报错。
    """
    root = profile(name).root
    if root is None:
        raise ValueError(f"{name} 没有上游代码目录")
    return root
