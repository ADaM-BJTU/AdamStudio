"""执行框架向项目声明的内容：一个只有三个字段的 Harness，每个 harnesses/<name>/profile.py 导出一个 PROFILE。

上游是各框架的 profile.py（构造它），下游是评测的运行声明，例如 Terminal-Bench 的 run_profiles() 把 harness 用作运行记录里的标识、把 label 用作展示名。
声明里不放模型清单、预算和凭据，那些属于评测。

数据类是 frozen 的，声明一旦导入就是一个常量，运行中不会被某个评测改掉。

例：harnesses/opencode/profile.py 的声明是
    Harness(harness="opencode", label="OpenCode", root=<项目根>/harnesses/opencode/upstream)
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Harness:
    """一个执行框架的身份与它在仓库里的位置。

    例：Harness(harness='rrsi-terminus2', label='RRSI · Terminus-2', root=None)。

    三个字段的用途：
    - harness：写入运行记录的标识。
      例：一次 RRSI 运行的 run.json 里 "harness": "rrsi-terminus2"，Terminal-Bench 的运行器按这个值选择怎样启动智能体。
    - label：展示名，界面原样显示，不自己翻译标识。
    - root：上游代码的位置，没有外部代码目录的框架（RRSI）为 None，此时 harnesses.upstream() 对它报错。
    """

    #: 写入运行记录、供评测在 run_profiles() 里引用的标识。
    harness: str
    #: 展示名。
    label: str
    #: 上游源码或安装目录，即 harnesses/<name>/upstream；不依赖外部代码的框架为 None。
    root: Path | None = None
