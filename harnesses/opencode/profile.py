"""OpenCode：上游源码在 upstream/，可直接运行的打包版本在 bin/（均不进 Git）。

OpenCode 是执行框架之一。
这个目录放两样东西：
- upstream/：OpenCode 源码仓库的检出，是声明里 root 指向的位置；
- bin/：可直接运行的 opencode 可执行文件和它使用的 rg，都是运行时产物，binary() 返回 opencode 的路径。
两个目录都不进 Git，新检出仓库后需要另行放置。

调用方是 Studio 后端（env_studio/backend/opencode/process.py 的 Host.ensure()）：它用这个路径在宿主机上启动常驻的 `opencode serve`，
  adam 助手的对话和题面解读都在这个服务里完成。
binary() 只定义在本模块，包的 __init__ 不转出它，所以要从 harnesses.opencode.profile 导入。
"""
import os
from pathlib import Path

from ..contract import Harness

HERE = Path(__file__).resolve().parent
PROFILE = Harness(harness="opencode", label="OpenCode", root=HERE / "upstream")


def binary() -> Path:
    """宿主机上可直接运行的 OpenCode 可执行文件；与它使用的 rg 放在同一目录。

    例：返回 <项目根>/harnesses/opencode/bin/opencode，同目录下还有 rg。

    文件不存在、不是普通文件或对当前用户没有可执行权限时抛 FileNotFoundError。
    调用方（Studio 后端的 Host.ensure()）把它转成"未找到项目的 OpenCode 运行环境"。
    """
    # bin/ 是另行放置的运行时产物：没放置、或放置后丢了可执行位，都在这里被发现，而不是等到启动时才报错。
    path = HERE / "bin" / "opencode"
    if not (path.is_file() and os.access(path, os.X_OK)):
        raise FileNotFoundError("未找到 OpenCode 可执行文件")
    return path
