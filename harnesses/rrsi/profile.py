"""RRSI · Terminus-2：登记已审核的 Git 快照，运行记录只引用登记过的版本。

RRSI 是一个执行框架，代码是另一个 Git 仓库里的 Python 包 harbor_terminus2（PACKAGE）。
为了让一次运行可以被复现，运行不去读那个仓库的工作区，而是把审核过的 commit 原样存成一个只读快照，运行记录里只写 commit。

登记表在 <项目根>/harnesses/rrsi/registry/，不进 Git，由 register() 从上游仓库生成。
每个已登记的 commit 一个子目录；
下面是登记了基线之后的样子：

    harnesses/rrsi/registry/
    └── be50316e1db05914068a973f322770ef08ed7ba1/      目录名是完整的 commit
        ├── revision.json                              登记记录：commit、tree、label、sha256
        └── harbor_terminus2/                          从该 commit 的 third_party/harbor_terminus2 导出
            ├── __init__.py、terminus_2.py、mechanisms.py …
            ├── templates/                            提示词模板
            └── LICENSE

revision.json 的真实内容：

    {"commit": "be50316e1db05914068a973f322770ef08ed7ba1",
     "tree": "e218366dff5d55de580c37d1d8638d64b520c6dc", "label": "H0 · Baseline",
     "sha256": "f3bdc20aad2015bc754fda34ed9af15f87487a4b8f089da825ac2752fe0b2bf1"}

sha256 是 fingerprint() 对 harbor_terminus2/ 目录算出的摘要；tree 是这个包在上游仓库里的 Git tree 对象。

对外函数：resolve() 按 commit 取登记记录，versions() 列出全部版本，register() 登记新快照，model() 取模型通道。
下游是 Terminal-Bench 的运行声明（run_profiles() 用 versions() 列出版本、用 MODELS 列出模型）和 launch.py（agent_config() 用 resolve() 核对版本后生成智能体配置）。
"""
import argparse
import hashlib
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from tools.records import read_json, write_json

from ..contract import Harness

# 声明里没有 root：RRSI 的代码按版本登记在 REGISTRY 里，没有固定的上游目录，harnesses.upstream('rrsi') 因此报错。
PROFILE = Harness(harness="rrsi-terminus2", label="RRSI · Terminus-2")
# 项目根目录；model() 从这里读 envscaler/shared/llm.yaml。
PROJECT = Path(__file__).resolve().parents[2]
#: 已登记版本的快照：每个子目录以 commit 命名，内含 harbor_terminus2 包与 revision.json。
REGISTRY = Path(__file__).resolve().parent / "registry"
# 基线版本：versions() 把它排在最前，Terminal-Bench 的运行声明把它作为 harness_revision 的默认值。
BASE = "be50316e1db05914068a973f322770ef08ed7ba1"
#: 本框架驱动的模型通道，均须为 OpenAI 兼容配置。
MODELS = ("glm-5.3-flash-workbuddy", "deepseek-v4.1-flash-workbuddy")
# 上游仓库里的包名，也是登记表里每个快照内的目录名。
PACKAGE = "harbor_terminus2"


def fingerprint(root):
    """目录内容的 SHA-256 摘要：按相对路径排序，把每个文件的"相对路径、NUL、内容摘要"依次喂进同一个 SHA-256。

    路径参与摘要，所以只改文件名也会改变结果；目录本身和空目录不参与。
    遇到符号链接抛 ValueError：链接的目标可以在快照目录之外，那样摘要就不再只取决于快照里的内容。

    例：fingerprint(<REGISTRY>/be50316e1db05914068a973f322770ef08ed7ba1/harbor_terminus2) 是 'f3bdc20aad2015bc754fda34ed9af15f87487a4b8f089da825ac2752fe0b2bf1'，
      与同目录 revision.json 的 sha256 一致。
    """
    digest = hashlib.sha256()
    # 先排序：摘要不依赖文件系统的枚举顺序，同一份内容在任何机器上算出同一个值。
    for file in sorted(root.rglob("*")):
        if file.is_symlink():
            raise ValueError("Harness 快照不能包含符号链接")
        if file.is_file():
            # 路径与内容之间用 NUL 分隔，路径不会被拼进内容里造成歧义。
            digest.update(file.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def resolve(revision):
    """按 commit 标识取已登记的版本；不存在、不唯一或校验失败都拒绝。

    revision 可以是 commit 的前缀，至少 7 个十六进制字符。
    返回值就是那个快照的 revision.json：

        {'commit': 'be50316e1db05914068a973f322770ef08ed7ba1', 'tree': 'e218366d…',
         'label': 'H0 · Baseline', 'sha256': 'f3bdc20a…'}

    例：resolve('be50316') 与 resolve('be50316e1db05914068a973f322770ef08ed7ba1') 返回同一个字典。

    三类拒绝，消息都直接显示给用户：
    1. 不是 7～40 位小写十六进制：'abc'、'BE50316'、123 都报"请选择已注册的 RRSI 版本"。
       先过这一道，revision 才能安全地拼进后面的 glob 模式；
    2. 匹配到的 revision.json 不是恰好一个：例如 'deadbeef' 报"RRSI 版本不存在或标识不唯一"。
       没有这个版本、或者两个已登记 commit 的前缀相同时都落在这一类；
    3. 校验失败报"RRSI 快照校验失败"：快照目录或包目录是符号链接、revision.json 的 commit 与目录名不一致、缺少 __init__.py，
         或者包的 fingerprint() 与登记时的 sha256 不同（快照里的文件被改过）。
    """
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{7,40}", revision):
        raise ValueError("请选择已注册的 RRSI 版本")
    # glob 按前缀匹配，所以短的 commit 也能定位到快照目录。
    matches = list(REGISTRY.glob(revision + "*/revision.json"))
    if len(matches) != 1:
        raise ValueError("RRSI 版本不存在或标识不唯一")
    root = matches[0].parent
    info = read_json(matches[0])
    # 每次解析都重算摘要：登记表不进 Git，磁盘上的快照被改动时要在这里被发现，而不是被悄悄拿来运行。
    if (root.is_symlink() or (root / PACKAGE).is_symlink() or info["commit"] != root.name
            or not (root / PACKAGE / "__init__.py").is_file()
            or fingerprint(root / PACKAGE) != info["sha256"]):
        raise ValueError("RRSI 快照校验失败")
    return info


def versions():
    """全部已登记版本，每项是一个 resolve() 的返回值；基线排在最前。

    例：登记表里只有基线时，返回只有一个元素的列表，形如
    [{'commit': 'be50316e1db05914068a973f322770ef08ed7ba1', 'tree': …,
      'label': 'H0 · Baseline', 'sha256': …}]。

    逐个解析意味着校验失败的快照会被悄悄跳过（不抛错），列表里只剩能用的版本。
    Terminal-Bench 的运行声明把每一项转成 HarnessVersion(commit, label) 供界面选择，所以列表里出现一个版本就等于它此刻通过了 resolve() 的校验。
    """
    items = []
    for record in REGISTRY.glob("*/revision.json"):
        # 单个快照损坏（读不出来或校验失败）只让这一个版本从列表里消失，不妨碍其他版本被列出。
        try:
            items.append(resolve(record.parent.name))
        except (OSError, ValueError, KeyError):
            continue
    # 排序键是（是否不是基线, label）：False 排在 True 前，所以基线第一，其余按 label 的字典序。
    return sorted(items, key=lambda item: (item["commit"] != BASE, item["label"]))


def register(repo, revision, label):
    """把上游仓库某个 commit 里的 harbor_terminus2 包登记为一个只读快照，返回写入的 revision.json。

    只由管理员在命令行执行：python3 -m harnesses.rrsi.profile <上游仓库路径> <commit 或前缀> <展示名>。
    基线快照登记时用的展示名是 "H0 · Baseline"。

    步骤：
    1. 用 git 把 revision 解析成完整 commit（rev-parse --verify <rev>^{commit}），
         再取该 commit 下 third_party/harbor_terminus2 的 tree 对象，仓库里的其他内容不进快照；
    2. 用 ls-tree 列出 tree 里的全部文件、cat-file 逐个取出内容，写进登记表目录内的一个临时目录；
    3. 写 revision.json，再把临时目录整体 rename 成 <REGISTRY>/<commit>。
       临时目录就在 REGISTRY 里，rename 落在同一个文件系统上，是原子的：不会出现"目录在、文件还没写完"的半成品快照被 resolve() 读到。

    拒绝的情况：
    - revision 不是 7～40 位十六进制，报"请提供已审核的 Git commit"；
    - tree 里有非常规文件，报"Harness 仅可包含常规文件"：符号链接（mode 120000）、子模块（类型是 commit）、其他 mode，或者路径是绝对路径、含 '..'。
      快照之后会被加进 sys.path 去导入，内容必须都是普通文件；
    - 包里没有 __init__.py，报"未找到 AgentHarness 包"。

    同一个 commit 已经登记过时不再导出，直接返回 resolve(commit)。
    """
    # repo 必须存在：strict=True 时路径不存在直接抛 FileNotFoundError。
    repo = repo.resolve(strict=True)
    # 先验格式：传给 git 的只会是一个十六进制 commit，而不是别的参数（例如 -- 开头的选项或分支名）。
    if not re.fullmatch("[0-9a-f]{7,40}", revision):
        raise ValueError("请提供已审核的 Git commit")

    def git(*args):
        """在上游仓库里执行一条 git 子命令，返回标准输出的字节；命令失败时抛 CalledProcessError。

        参数以列表形式传给子进程，不经过 shell。
        safe.directory 让 git 接受不属于当前用户的仓库目录。
        """
        return subprocess.check_output(["git", "-c", f"safe.directory={repo}", "-C", str(repo), *args])

    commit = git("rev-parse", "--verify", revision + "^{commit}").decode().strip()
    # 只取 third_party/harbor_terminus2 这个子目录对应的 tree。
    tree = git("rev-parse", f"{commit}:third_party/{PACKAGE}").decode().strip()
    # 登记表目录只给本用户（0o700）。
    REGISTRY.mkdir(parents=True, exist_ok=True, mode=0o700)
    # 已经登记过就不再导出（重复执行是幂等的），但仍然走一遍 resolve() 的校验再返回。
    if (REGISTRY / commit).exists():
        return resolve(commit)
    # 临时目录建在 REGISTRY 里面，最后一步的 rename 才落在同一个文件系统上。
    with TemporaryDirectory(dir=REGISTRY) as tmp:
        root = Path(tmp) / commit
        # ls-tree -r -z 的每一行是 '<mode> <类型> <对象>\t<路径>'，行之间用 NUL 分隔，路径含空格也不会被拆开。
        for row in git("ls-tree", "-rz", tree).split(b"\0"):
            if not row:
                continue
            metadata, name = row.decode().split("\t", 1)
            mode, kind, blob = metadata.split()
            path = Path(name)
            # 120000 是符号链接，160000 是子模块（类型为 commit），都不是能原样写出的普通文件。
            if kind != "blob" or mode not in ("100644", "100755") or path.is_absolute() or ".." in path.parts:
                raise ValueError("Harness 仅可包含常规文件")
            file = root / PACKAGE / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(git("cat-file", "blob", blob))
            # 只读权限：Git 模式是 100755 的文件给 0o500，其余 0o400。
            # 基线快照里的文件都是 0o400。
            file.chmod(0o500 if mode == "100755" else 0o400)
        if not (root / PACKAGE / "__init__.py").is_file():
            raise ValueError("未找到 AgentHarness 包")
        info = dict(commit=commit, tree=tree, label=label, sha256=fingerprint(root / PACKAGE))
        write_json(root / "revision.json", info)
        # 登记记录写好后整体改名发布；在这一步之前，REGISTRY 下不存在以这个 commit 命名的目录。
        root.rename(REGISTRY / commit)
    return info


def model(model_id):
    """模型在 envscaler/shared/llm.yaml 里的通道配置，即 models.<model_id> 下的整个映射。

    只接受 MODELS 里的名字，其余一律报"未配置的 RRSI 模型"：例：model('glm-5.3-flash-ark1')，它在 llm.yaml 里存在，但不是 RRSI 声明要驱动的模型。

    例：model('glm-5.3-flash-workbuddy') 返回的映射里 provider='openai'、model='glm-5.3-flash-workbuddy'、reasoning_effort='high'、max_tokens=50000、context_window=250000，
      另外还有 base_url 和 api_key_env。
    api_key_env 只是环境变量的名字，密钥值在项目根目录的私有 .env 里，本函数不读它。

    provider 不是 'openai' 时报"RRSI 需要 OpenAI 兼容的模型配置"：launch.agent_config() 生成的配置按 OpenAI 的 chat 接口调用，通道不是这个接口就对不上。
    """
    if model_id not in MODELS:
        raise ValueError("未配置的 RRSI 模型")
    data = yaml.safe_load((PROJECT / "envscaler/shared/llm.yaml").read_text())["models"][model_id]
    if data["provider"] != "openai":
        raise ValueError("RRSI 需要 OpenAI 兼容的模型配置")
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="登记已审核的本地 RRSI Harness commit（仅管理员执行）")
    parser.add_argument("repo", type=Path)
    parser.add_argument("revision")
    parser.add_argument("label")
    args = parser.parse_args()
    print(register(args.repo, args.revision, args.label))
