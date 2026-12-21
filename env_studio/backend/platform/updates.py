"""Studio 原地更新：版本只认 HEAD 上的正式 Git 标签，发行说明来自 origin 对应的 GitHub Release。

例：v1.2.0 → v1.3.0，下载只新增 refs/tags/v1.3.0，确认后才把工作树切到对应提交。
不移动开发分支，保留旧标签；切换之后由 rebuild() 按新代码重新构建，restart() 在原进程里重启来加载它。

本地的东西跟着一起过去，不要求工作区是干净的（survey 先看能不能带，switch 再切）：
- 未跟踪的新文件（例：Adam 装的评测）和没被新版动过的文件的修改，原样留在工作区里；
- 新版也动过的文件的修改（例：两边都改了 registry.py）：切换之前先收进 git stash，切过去再放回来，由 Git 做三方合并，各改各的地方能自动合上；
- 当前提交之上的本地提交：切过去之后逐个接到新版之上（cherry-pick）。
只有真合不上的才拦住更新并列出文件：两边把同一处改成了不一样的样子，或者新版要写入的文件在本地已经有一份。
切换中途任何一步没走完，都退回更新前的提交和改动（见 _rollback）。

读 GitHub Release 要能读这个仓库：仓库是私有的时，匿名访问读不到。
认证按顺序取：装了 gh 就用本机的 GitHub 登录；没有 gh 就沿用 git 访问 GitHub 的凭据（见 _credential）。
"""
import atexit
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

import httpx

from . import project
from .errors import BadReply, Conflict

TAG = re.compile(r'v?(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})', re.ASCII)
REMOTE = re.compile(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?', re.ASCII)


def version(tag):
    """例：v1.10.0 比 v1.9.0 新，预发布标签 v2.0.0-rc.1 不参与正式更新。"""
    match = TAG.fullmatch(tag)
    return tuple(map(int, match.groups())) if match else ()


def _run(*command, timeout=20, env=None):
    # 不把远程地址、认证提示或 Git 的原始错误交给浏览器。
    environment = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GH_PROMPT_DISABLED': '1', **(env or {})}
    try:
        return subprocess.run(command, cwd=project.ROOT, env=environment, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise BadReply('版本检查未完成，请检查 Git 安装、网络和仓库访问权限。') from None


def _raw(*args, timeout=20, error='无法读取项目版本，请确认项目是完整的 Git 工作区。'):
    """跑一条 Git 命令，输出原样返回（去掉首尾空白会出错：-z 分隔的状态输出里第一个字段以空格开头，例：未暂存的修改是 " M 路径"）。"""
    result = _run('git', '--no-optional-locks', *args, timeout=timeout)
    if result.returncode:
        raise Conflict(error)
    return result.stdout.decode('utf-8', errors='replace')


def git(*args, timeout=20, error='无法读取项目版本，请确认项目是完整的 Git 工作区。'):
    return _raw(*args, timeout=timeout, error=error).strip()


def head():
    """只操作项目本身。解压版嵌在另一个仓库中时也不能切换外层仓库。"""
    if not (project.ROOT / '.git').exists() or Path(git('rev-parse', '--show-toplevel')).resolve() != project.ROOT.resolve():
        raise Conflict('当前目录不是 Git 工作区，请用 git clone 安装后再更新。')
    return git('rev-parse', '--verify', 'HEAD')


def _status():
    """工作区里还没提交的东西，分成两类返回 (改动的已跟踪文件, 未跟踪的文件)，都是相对项目根的路径。
    例：改过 configs/pricing.yaml、新添了 benchmarks/demo/ 下的两个文件时返回 ({'configs/pricing.yaml'}, {'benchmarks/demo/a.py', 'benchmarks/demo/b.py'})。
    抛 Conflict（409）：索引里有没解决的合并冲突。
    """
    fields = _raw('status', '--porcelain', '-z', '--untracked-files=all', '--ignore-submodules=none').split('\0')
    tracked, untracked, at = set(), set(), 0
    while at < len(fields):
        entry = fields[at]
        at += 1
        if not entry:
            continue
        state, path = entry[:2], entry[3:]
        if 'U' in state or state in ('DD', 'AA'):
            raise Conflict('有合并冲突还没解决，请先处理再更新。')
        if state == '??':
            untracked.add(path)
            continue
        tracked.add(path)
        if state[0] in 'RC':
            # 改名或复制：紧接着的字段是原来的路径，两边都算。
            tracked.add(fields[at])
            at += 1
    return tracked, untracked


def _nearest(commit):
    """commit 或它之前最近的一个正式版本标签；一个都没有时是 None。"""
    result = _run('git', '--no-optional-locks', 'describe', '--tags', '--abbrev=0', '--always', '--match', 'v[0-9]*', commit)
    name = result.stdout.decode('utf-8', errors='replace').strip()
    return name if result.returncode == 0 and version(name) else None


def current():
    """当前版本和本地改动：{commit, tag, base, branch, dirty, changes}。
    tag 是指向当前提交的正式版本标签；当前提交在某个版本之上还有本地提交时没有这样的标签，tag 是 None，
    base 是它之前最近的那一个，比较版本高低用它。changes 是本地改动的数量：tracked（改动的已跟踪文件）、untracked（未跟踪的文件）、ahead（base 之上的提交数）。
    """
    commit = head()
    tags = git('tag', '--points-at', commit).splitlines()
    tag = max((t for t in tags if version(t)), key=version, default=None)
    tracked, untracked = _status()
    base = tag or _nearest(commit)
    ahead = int(git('rev-list', '--count', f'{base}..{commit}')) if base and not tag else 0
    return {'commit': commit, 'tag': tag, 'base': base, 'branch': git('branch', '--show-current'),
            'dirty': bool(tracked or untracked),
            'changes': {'tracked': len(tracked), 'untracked': len(untracked), 'ahead': ahead}}


def repository():
    remote = git('remote', 'get-url', 'origin', error='未配置 Git 远端 origin。')
    match = REMOTE.fullmatch(remote)
    if not match or any(name in {'.', '..'} for name in match[1].split('/')):
        raise Conflict('更新中心需要指向 GitHub 仓库的 HTTPS 或 SSH origin。')
    return match[1]


def _credential():
    """git 访问 GitHub 用的凭据：返回令牌，取不到时是空串。

    能更新的机器本来就能 git fetch 这个仓库，所以没有 gh 时读发布信息也用它，不必再登录一次。
    例：git 配了 credential.helper=store 时，git credential fill 从保存的文件里取出令牌，这里返回它。

    只问 git 自己的凭据助手（credential.helper），不读任何凭据文件。
    助手要向用户询问时一律不让问：Studio 是服务进程，没有人可以回答，等它只会卡住。
    令牌只用在发给 api.github.com 的请求头里，不写日志、不进错误消息。
    """
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': '/bin/false', 'SSH_ASKPASS': '/bin/false'}
    try:
        result = subprocess.run(['git', '--no-optional-locks', '-c', 'core.askPass=', 'credential', 'fill'],
                                cwd=project.ROOT, env=env, input=b'protocol=https\nhost=github.com\n\n',
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    if result.returncode:
        return ''
    for line in result.stdout.decode('utf-8', errors='replace').splitlines():
        name, separator, value = line.partition('=')
        if separator and name == 'password':
            return value.strip()
    return ''


def _github(path):
    """读 GitHub API 的一条路径，返回它给的 JSON。

    认证按顺序取：装了 gh 时用本机的 GitHub 登录；否则用 git 访问 GitHub 的凭据（_credential）。
    两样都没有时匿名访问，公开仓库这样也读得到；私有仓库这时读不到，由下面换成给用户看的原因。
    """
    if shutil.which('gh'):
        result = _run('gh', 'api', '--hostname', 'github.com', path)
        if result.returncode == 0:
            try:
                return json.loads(result.stdout)
            except ValueError:
                raise BadReply('无法解析 GitHub Release。') from None
    headers = {}
    token = _credential()
    if token:
        headers['Authorization'] = 'Bearer ' + token
    try:
        response = httpx.get('https://api.github.com/' + path, headers=headers, timeout=12)
        if response.status_code == 404 and path.endswith('/latest'):
            return None
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise BadReply('无法读取 GitHub Release，请检查网络，以及这台机器能否访问该仓库'
                       '（装了 gh 要先登录，没装则给 git 配好 GitHub 的凭据）。') from None


def latest():
    repo = repository()
    path = f'repos/{repo}/releases'
    release = _github(path + '/latest')
    if release is None:
        # GitHub 对没有正式版和无读取权限都返回 404，只有列表可读时才能报告尚未发布。
        if isinstance(_github(path + '?per_page=1'), list):
            return None
    if not isinstance(release, dict) or release.get('draft') or release.get('prerelease'):
        raise BadReply('未读到可安装的正式 Release。')
    tag = release.get('tag_name') or ''
    if not isinstance(tag, str) or not version(tag):
        raise Conflict('最新 Release 的标签不是正式版本号，示例：v1.2.0。')
    return {'tag': tag, 'repository': repo, 'url': f'https://github.com/{repo}/releases/tag/{tag}',
            'notes': str(release.get('body') or '')[:24000], 'published': release.get('published_at')}


@contextmanager
def exclusive():
    """与评测派发共用 dispatch.lock，检查和切换之间不能启动批次。"""
    project.CACHE.mkdir(parents=True, exist_ok=True)
    with (project.CACHE / 'dispatch.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Conflict('评测或更新正在执行，请结束后再试。') from None
        yield


def _validate(commit, tag, repo):
    local = current()
    if commit != local['commit']:
        raise Conflict('当前提交已变化，请重新检查更新。')
    if not version(tag) or version(tag) <= version(local['base'] or ''):
        raise Conflict('只能更新到更高的正式版本。')
    git_dir = Path(git('rev-parse', '--absolute-git-dir'))
    if any((git_dir / name).exists() for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'BISECT_LOG', 'index.lock')):
        raise Conflict('当前有未完成的 Git 操作，请先完成后再试。')
    if repo != repository():
        raise Conflict('远端仓库已变化，请重新检查更新。')


def _release(commit, tag, repo):
    _validate(commit, tag, repo)
    release = latest()
    if not release or (release['tag'], release['repository']) != (tag, repo):
        raise Conflict('最新正式版本已变化，请重新检查更新。')


def _target(tag, commit):
    target = git('rev-parse', '--verify', f'refs/tags/{tag}^{{commit}}', error='未找到版本标签，请重新下载。')
    # 当前提交要和新版有共同的历史：它可以是新版之前的某个版本，也可以是在某个版本之上多了本地提交；完全没有交集的不动。
    git('merge-base', commit, target, error='当前提交和正式版没有共同的历史，已保留本地版本。')
    git('cat-file', '-e', f'{target}:env_studio/run.sh', error='该版本不包含 Studio 启动入口。')
    return target


def _names(*args):
    """git diff --name-only -z … 列出的路径。"""
    return {name for name in _raw('diff', *args).split('\0') if name}


def _blob(spec):
    """Git 里的一个文件（<提交>:<路径>）的内容；那个提交里没有它时是 None。"""
    result = _run('git', '--no-optional-locks', 'cat-file', 'blob', spec)
    return result.stdout if result.returncode == 0 else None


def _working(path):
    """工作区里一个文件此刻的内容（符号链接取它指向的路径）；本地删了它或者读不了时是 None。"""
    file = project.ROOT / path
    try:
        return os.readlink(file).encode() if file.is_symlink() else file.read_bytes()
    except OSError:
        return None


def _merges(base, ours, theirs):
    """同一份文件的三个版本能不能自动三方合并（base 是共同的出发点）：能时为真。
    两边改成了同一个样子算能合；有一边是新加的或者删掉的文件、另一边不是同样的做法，算合不上。
    例：base、ours、theirs 是同一个 Python 文件的前后三个版本，ours 和 theirs 改的是不同的函数时为真，改的是同一行时为假。
    """
    if ours == theirs:
        return True
    if base is None or ours is None or theirs is None:
        return False
    # 三个版本写进系统临时目录里的一个一次性目录（不写进项目目录），git merge-file 把它们合成一份写到标准输出：
    # 退出码是冲突的处数（合不上时大于 0），出了错是负数。
    with tempfile.TemporaryDirectory(prefix='studio-update-') as folder:
        for name, data in zip(('ours', 'base', 'theirs'), (ours, base, theirs)):
            (Path(folder) / name).write_bytes(data)
        merged = _run('git', 'merge-file', '-p', '--quiet', *(str(Path(folder) / name) for name in ('ours', 'base', 'theirs')))
    return merged.returncode == 0


def survey(old, target):
    """从提交 old 切到提交 target 之前，看本地的东西能不能跟着过去。只读，不动工作区。返回：
    - tracked、untracked：改动的已跟踪文件和未跟踪的文件（见 _status）；
    - commits：old 之上、target 里没有的提交，按先后排好，切换之后逐个接到 target 之上；
    - merged：没提交的修改里，新版也动过、但能自动三方合并的文件，切换时要先收进 stash 再放回来；
    - conflicts：没提交的修改或本地提交和新版把同一处改得不一样、合不上的文件；
    - occupied：新版要写入、本地已经有一份的文件（未跟踪的，或者被忽略的）。
    例：本地改了 registry.py，新版也改了它的另一处时 merged 是 ['env_interface/registry.py']；改的是同一处时它在 conflicts 里。
    """
    tracked, untracked = _status()
    base = git('merge-base', old, target)
    commits = git('rev-list', '--reverse', '--no-merges', f'{base}..{old}').splitlines() if base != old else []
    changed = _names('--name-only', '-z', base, target)
    conflicts = []
    for path in sorted(_names('--name-only', '-z', base, old) & changed) if commits else []:
        if not _merges(_blob(f'{base}:{path}'), _blob(f'{old}:{path}'), _blob(f'{target}:{path}')):
            conflicts.append(path)
    merged = []
    for path in sorted(tracked & changed):
        if _merges(_blob(f'{old}:{path}'), _working(path), _blob(f'{target}:{path}')):
            merged.append(path)
        else:
            conflicts.append(path)
    occupied = [path for path in sorted(_names('--name-only', '--diff-filter=A', '-z', old, target))
                if os.path.lexists(project.ROOT / path)]
    return {'tracked': tracked, 'untracked': untracked, 'commits': commits, 'merged': merged,
            'conflicts': sorted(conflicts), 'occupied': occupied}


def _counted(plan):
    """给页面看的本地改动概览：各项的数量。"""
    return {name: len(plan[name]) for name in ('tracked', 'untracked', 'commits', 'merged')}


def _listed(paths):
    return '、'.join(paths[:10]) + (f' 等 {len(paths)} 个文件' if len(paths) > 10 else '')


def _refuse(plan):
    """本地的东西有带不到新版的时抛 Conflict（409），把文件列出来；这时什么都不该动。"""
    if not plan['conflicts'] and not plan['occupied']:
        return
    parts = []
    if plan['conflicts']:
        parts.append('本地改动和新版把同一处改成了不一样的样子，没法自动合并：' + _listed(plan['conflicts']))
    if plan['occupied']:
        parts.append('新版要写入的文件在本地已经有一份：' + _listed(plan['occupied']))
    raise Conflict('更新没有做，Studio 还在更新前的版本。' + '；'.join(parts) + '。请先处理这些文件再更新。')


def _stash(tracked, label):
    """把改动的已跟踪文件（tracked）收进 git stash，留下干净的已跟踪部分；未跟踪的文件不动。收不起来时抛错。"""
    # 路径按字面传（GIT_LITERAL_PATHSPECS）：文件名里的 *、? 不能当成通配符。
    if _run('git', 'stash', 'push', '-m', f'studio-update: {label}', '--', *sorted(tracked),
            env={'GIT_LITERAL_PATHSPECS': '1'}).returncode:
        raise Conflict('没法暂时收起本地的修改，更新没有做。')


def _unstash():
    """把 _stash 收起来的修改放回当前的工作区：先连暂存状态一起还原，还原不了暂存状态时只还原内容。stash 没能放回去时它仍留着，这里抛错。"""
    for options in (('--index',), ()):
        if _run('git', 'stash', 'pop', *options).returncode == 0:
            return
    raise Conflict('本地的修改没能放回新版。')


def _rollback(old, stashed, tracked):
    """切换没走完时退回原样：HEAD 回到 old，这次收进 stash 的修改放回来。用不抛错的调用，别盖住真正的原因。
    stashed 只在这次真的收起了一个 stash 时为真：没收起来就不能 pop，不然弹出来的是用户自己原有的 stash。
    stashed 为假而 tracked 非空时，本地的修改还在工作区里带着（没有收进 stash），这时不能动工作区，只能把 HEAD 换回去。
    """
    git_dir = Path(git('rev-parse', '--absolute-git-dir'))
    if (git_dir / 'CHERRY_PICK_HEAD').exists():
        _run('git', 'cherry-pick', '--abort')
    if head() != old:
        # 到这一步，本地未提交的修改要么已经收进了 stash，要么本来就没有：把已跟踪的文件整体退回不丢东西（未跟踪的文件不受影响）。
        if stashed or not tracked:
            _run('git', 'reset', '--hard', '-q')
        _run('git', 'checkout', '--detach', old)
    if stashed and head() == old:
        _run('git', 'stash', 'pop')


def _stashes(plan):
    """这次切换要不要先把改动的已跟踪文件收进 stash：有要三方合并的文件时要；有本地提交要接上去时也要，cherry-pick 要求已跟踪的部分是干净的。"""
    return bool(plan['tracked']) and bool(plan['merged'] or plan['commits'])


def switch(old, target, plan, label):
    """把工作区从提交 old 切到提交 target，带上 plan（见 survey）里能带的本地东西。返回切换后的提交和带过去的数量。
    例：本地改了 registry.py 而新版也改了它时，先后是 stash、checkout、stash pop；有本地提交时在 checkout 之后多一步 cherry-pick。
    没走完就抛错并退回原样（_rollback）。退不回去时错误里说明修改还在 git stash 里。
    """
    state = {'stashed': False}
    try:
        _carry(old, target, plan, label, state)
    except BaseException:
        _rollback(old, state['stashed'], bool(plan['tracked']))
        if head() != old:
            raise Conflict('更新没有完成，也没能退回更新前的版本：本地修改还在 git stash 里（终端里 git stash list 可以看到），请到终端里处理。') from None
        raise
    return {'commit': head(), 'kept': _counted(plan)}


def _carry(old, target, plan, label, state):
    """switch 的实现。state['stashed'] 记下这次是否真的收起了一个 stash，回滚时只放回这一个。"""
    if _stashes(plan):
        _stash(plan['tracked'], label)
        state['stashed'] = True
        left, _ = _status()
        if left:
            raise Conflict('有本地修改没能暂时收起来，更新没有做。')
    git('checkout', '--detach', '--no-overwrite-ignore', '--no-recurse-submodules', target, timeout=180,
        error='无法切换版本：新版要写入的文件在本地已经有了，或者 Git 工作区的状态不允许切换。')
    if plan['commits']:
        # 接上去的提交沿用原作者；这台机器没配 Git 的提交者身份时补一个，不然 cherry-pick 提交不了。
        identity = {}
        if _run('git', 'config', 'user.email').returncode:
            identity = {'GIT_COMMITTER_NAME': 'Studio', 'GIT_COMMITTER_EMAIL': 'studio@localhost'}
        # 变成空提交的也留下（它的改动新版里已经有了），不然 cherry-pick 会停在那里。
        if _run('git', 'cherry-pick', '--allow-empty', '--keep-redundant-commits', *plan['commits'], timeout=180,
                env=identity).returncode:
            raise Conflict('本地提交接到新版之上时合不上。')
    if state['stashed']:
        _unstash()


def prepare(commit, tag, repo):
    """例：只下载 v1.3.0，不改 HEAD、索引和工作区；同名标签被重打时 Git 拒绝覆盖。
    下载完顺手看本地的东西能不能带到新版（survey）：带不上的在这里就拒绝并列出文件，什么都不动。local 是能带的数量。
    """
    with exclusive():
        _release(commit, tag, repo)
        ref = f'refs/tags/{tag}'
        git('fetch', '--no-tags', '--no-recurse-submodules', '--no-write-fetch-head', 'origin', f'{ref}:{ref}',
            timeout=180, error='无法下载正式标签，请检查网络、仓库权限或同名标签冲突。')
        target = _target(tag, commit)
        plan = survey(commit, target)
        _refuse(plan)
        return {'target': target, 'local': _counted(plan)}


def apply(commit, tag, repo, target, ensure_idle):
    """下载后再次确认远端标签和执行状态，只按校验过的提交切换；本地的东西按 survey 的结果一起带过去（switch）。
    返回 {tag, commit, kept}：commit 是切换后的提交（接了本地提交时它在新版之上），kept 是带过去的本地改动的数量。
    """
    with exclusive():
        _release(commit, tag, repo)
        ref = f'refs/tags/{tag}'
        remote = git('ls-remote', '--refs', '--exit-code', 'origin', ref, error='远端正式标签不可用，请重新检查。')
        if remote != f'{git("rev-parse", ref)}\t{ref}' or _target(tag, commit) != target:
            raise Conflict('版本标签已变化，请重新检查更新。')
        ensure_idle()
        _validate(commit, tag, repo)
        plan = survey(commit, target)
        _refuse(plan)
        return {'tag': tag, **switch(commit, target, plan, f'{commit[:8]} -> {tag}')}


#: 重新构建最多等多久（秒）：要装依赖、构建网页，网络慢时会比较久。
BUILD = 30 * 60
#: 自检最多等多久（秒）。
CHECK = 10 * 60
#: 带回给页面的输出末尾最多这么多个字符：只够看出原因，不带回整份日志。
TAIL = 1200


def _local(command, timeout, log=None):
    """在项目根目录运行一条维护命令，继承本进程的环境（PATH 里的 node、npm、rg 要靠它）。
    log 是打开来写的文件时输出写进它，否则留在内存里。返回 (退出码, 输出的末尾)；超时或起不来时退出码是 1，末尾是一句原因。
    """
    try:
        result = subprocess.run(command, cwd=project.ROOT, env=os.environ, stdin=subprocess.DEVNULL, timeout=timeout,
                                stdout=log if log is not None else subprocess.PIPE, stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired:
        return 1, f'命令超过 {timeout} 秒没有结束，已停止它。'
    except OSError as exc:
        return 1, f'无法运行 {command[0]}：{exc.strerror}。'
    return result.returncode, (result.stdout or b'').decode('utf-8', errors='replace')[-TAIL:].strip()


def _tail(path, start=0):
    """一份日志从第 start 个字节起的末尾（最多 TAIL 个字符）；读不到时是空串。
    start 是这次运行之前日志的大小：日志是追加写的，只带这一次的输出，上一次的结果不混进来。
    """
    try:
        with open(path, 'rb') as stream:
            stream.seek(start)
            return stream.read().decode('utf-8', errors='replace')[-TAIL:].strip()
    except OSError:
        return ''


def rebuild():
    """切换代码之后、重启之前的一步：在项目根目录运行 ./studio.sh setup，按新代码重新安装依赖并构建网页。
    输出追加到 cache/env-studio/update.log（可能带着本机的路径，只在运行 Studio 的电脑上查看）。
    返回 (退出码, 这次输出的末尾)。
    """
    project.CACHE.mkdir(parents=True, exist_ok=True)
    log = project.CACHE / 'update.log'
    start = log.stat().st_size if log.exists() else 0
    with open(log, 'ab') as stream:
        code, note = _local(['bash', str(project.ROOT / 'studio.sh'), 'setup'], BUILD, stream)
    return code, note or _tail(log, start)


def check():
    """新代码能不能用：运行自检（scripts.studio_doctor，和 ./studio.sh doctor 相同）。Adam 还没配置也算通过，它只影响对话。
    返回 (退出码, 输出的末尾)。
    """
    return _local([sys.executable, '-B', '-m', 'scripts.studio_doctor'], CHECK)


def restart():
    """在原进程里重启 Studio：用启动本进程的命令行把自己换成一个新进程，加载磁盘上的新代码。

    进程号、父进程、终端、标准输出和环境变量（例：STUDIO_PORT）都不变，所以启动它的那一方不受影响：
    终端里的 Ctrl+C 照常能停，在外面等着这个进程的程序也看不到它退出；端口跟着环境变量走，重启后还在原来的端口上。
    例：以 env_studio/.venv/bin/python -B -m uvicorn env_studio.backend.main:app --port 8765 启动的进程，restart() 之后进程号和命令行相同。

    分两步：先给自己发 SIGINT，uvicorn 按正常退出收尾（main.py 的 lifespan：结束助手服务等），
    解释器退出时再由登记在 atexit 里的 exec 换成新进程。exec 失败时异常留在标准错误上，进程照常退出，到终端里重新启动即可。
    """
    # 解释器用绝对路径（sys.executable）：启动时写的可能是相对路径，这里按它原样再执行其余部分。
    command = [sys.executable, *sys.orig_argv[1:]]
    atexit.register(lambda: os.execv(command[0], command))
    os.kill(os.getpid(), signal.SIGINT)
