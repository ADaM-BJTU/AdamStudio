"""更新中心：只向本机开放；下载结束前取消时，浏览器不会发起切换请求。
本地改动不拦更新：未跟踪的文件和没被新版动过的修改原样保留，重叠的文件做三方合并，本地提交接到新版之上（platform/updates.py 的 survey、switch）；
只有合不上的才在下载之后拒绝并列出文件。

重启在原进程里进行（platform/updates.py 的 restart）：有已切换、还没重启的版本时，重启之前先按新代码重新构建。
进行中的一次重启记在 progress 里；页面每两秒读一次状态（GET），服务回来之后刷新页面。
"""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
import threading
import time

from ..opencode import client, process
from ..platform import updates
from ..platform.errors import Conflict, StudioError


def local_only(request: Request):
    if not request.state.local:
        raise Conflict('请从运行 Studio 的电脑打开更新中心。')


router = APIRouter(prefix='/api/updates', dependencies=[Depends(local_only)])
installed = None
#: 正在进行或刚刚失败的一次重启：{"phase": 阶段, "detail": 原因}，没有时是 None。
#: 阶段：rebuilding（按新代码重新构建）、checking（自检）、restarting（正在退出并重启）、failed（没有重启，仍在运行重启前的版本）。
progress = None


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    commit: str = Field(pattern=r'^[0-9a-f]{40,64}$')
    repository: str = Field(max_length=180)
    tag: str = Field(max_length=32)


class Download(Selection):
    target: str = Field(pattern=r'^[0-9a-f]{40,64}$')


class Restart(BaseModel):
    """重启的请求体，只认布尔值。rebuild 为真时即使没有切换过代码也先重新构建（例：手工更新过依赖之后）。"""

    model_config = ConfigDict(extra='forbid', strict=True)
    rebuild: bool = False


@router.get('')
def status():
    return {**updates.current(), 'restart': installed is not None, 'restarting': progress}


@router.post('/check')
def check():
    release = updates.latest()
    local = status()
    # 比较用 base：当前提交在某个版本之上还有本地提交时没有指向它的标签，但版本还是那一个。
    available = bool(release and updates.version(release['tag']) > updates.version(local['base'] or ''))
    return {'release': release, 'local': local, 'available': available}


@router.post('/prepare')
def prepare(body: Selection):
    if installed:
        raise Conflict('请先重启 Studio 以加载已安装的版本。')
    return updates.prepare(body.commit, body.tag, body.repository)


@router.post('/apply')
def apply(body: Download):
    global installed
    if installed:
        raise Conflict('请先重启 Studio 以加载已安装的版本。')
    installed = updates.apply(body.commit, body.tag, body.repository, body.target, client.ensure_idle)
    return installed


def _report(phase, detail=''):
    global progress
    progress = {'phase': phase, 'detail': detail}


def _restart(rebuild):
    """后台线程里做一次重启：重新构建 → 自检 → 在原进程里重启。任何一步没过都留在重启前的版本，把原因记进 progress。

    助手服务在重新构建之前先结束：构建会替换它的可执行文件和依赖。不重新构建时不动它，由退出时的收尾来结束（见 platform/updates.py 的 restart）。
    """
    try:
        if rebuild:
            _report('rebuilding')
            process.SERVER.stop()
            code, note = updates.rebuild()
            if code:
                raise Conflict('新版本没有构建成功，Studio 仍在运行重启前的版本。可以在终端里运行 ./studio.sh setup 查看原因。\n' + note)
            _report('checking')
            code, note = updates.check()
            if code:
                raise Conflict('新版本没有通过自检，Studio 仍在运行重启前的版本。\n' + note)
        _report('restarting')
        # 留一点时间让状态接口把"正在重启"交给页面，再去触发退出。
        time.sleep(1.5)
        updates.restart()
    except StudioError as exc:
        _report('failed', str(exc))
    except Exception as exc:
        _report('failed', f'重启没有完成（{type(exc).__name__}），Studio 仍在运行重启前的版本。')


@router.post('/restart')
def restart(body: Restart):
    """在原进程里重启 Studio（见 _restart）：切换过代码、还没重启时先重新构建，请求里写了 rebuild 时也重新构建。
    有对话或后台命令在执行（client.ensure_idle）、有评测或更新正在进行（dispatch.lock）时拒绝（409），已经在重启时也拒绝。
    响应是 {rebuild}；之后页面读 GET 的状态跟进。
    """
    if progress and progress['phase'] != 'failed':
        raise Conflict('Studio 正在重启，请稍候。')
    client.ensure_idle()
    with updates.exclusive():
        pass
    rebuild = bool(installed) or body.rebuild
    _report('rebuilding' if rebuild else 'restarting')
    threading.Thread(target=_restart, args=(rebuild,), name='studio-restart', daemon=True).start()
    return {'rebuild': rebuild}
