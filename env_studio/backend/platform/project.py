"""Studio 访问项目的唯一接缝：统一环境接口的入口，以及 Studio 唯一自己持有的目录。

workspace、evaluation、assistant、opencode 各层都从这里取 api、ROOT、CACHE，不自己 import env_interface、不自己拼项目路径。
只留这一个接缝是为了可替换：本地测试把它换成一个内存里的接口和一个临时目录，做法是——

    api = EnvInterface.__new__(EnvInterface)                   # 不经 __init__：不注册任何内置适配器
    api.register(<一个只存在于内存里的评测适配器>)
    patch.object(project, 'api', api)
    patch.object(project, 'ROOT', <临时目录>)
    patch.object(project, 'CACHE', <临时目录> / 'studio-cache')

测试因此既不读也不写磁盘上真实的评测数据。
各层都是用时写 project.api.xxx()，而不是在导入时把 api 抄进自己的名字空间，替换才会对它们生效。
api 是 env_interface.registry 里的 EnvInterface 实例：list_benchmarks()、list_tasks()、describe()、run_profiles()、suites()、adapter() 等都从这里按评测标识取，
  未注册的评测在 adapter() 处抛 InterfaceError。
harnesses() 列出已登记的执行框架，读的是 harnesses 层的登记表（每次调用都按磁盘上此刻的登记表，服务运行中新接入的框架也在里面）；各层同样在用时写 project.harnesses()。
adapters() 列出源码里声明的全部评测适配器，连同它是不是随包发布的内置评测（接入新评测时的进度清单用）；adapter_failures() 列出写好了但加载不了的适配器和原因。

ROOT 是项目根，由 env_interface 按 registry.py 所在位置推出。
CACHE 是 <项目根>/cache/env-studio/，Studio 唯一自己持有的目录，只放三类东西：

    cache/env-studio/dispatch.lock           批次派发锁，同一时刻只允许一个批次在执行（evaluation.center.submit）
    cache/env-studio/preview-explanations/   题面解读的缓存，每个 <sha256>.json 一份（workspace.explanation）
    cache/env-studio/opencode/               Studio 托管的 OpenCode 服务的 HOME、临时目录和 server.log（opencode.process）
                                             对话历史就在这个 HOME 下的会话库里

评测的分支、批次、题集都不放在这里，各归各评测的 output/，位置由 env_interface.core.layout 声明。
"""
from env_interface import api
from env_interface.registry import declared as declared_adapters
from env_interface.registry import failures as failed_adapters
from harnesses import profile as harness_profile
from harnesses import registered as registered_harnesses

# 在导入时取值：ROOT 来自接口实例的 repo_root，CACHE 由它拼出。
ROOT = api.repo_root
#: 只放可以随时丢弃的缓存和运行时锁；其余产物都归到各评测的 output/ 下。
CACHE = ROOT / 'cache' / 'env-studio'


def harnesses():
    """已登记的执行框架，按登记顺序，每项 {"name", "harness", "label"}。读的是 harnesses 层的登记表，名字不在这里写死。

    name 是登记的目录名，harness 是写进运行声明和运行记录的标识，两者不一定相同，label 是展示名。
    例：返回的第一项是 {"name": "frame", "harness": "frame-v1", "label": "框架甲"}。
    评测目录（evaluation/catalog.py 的 harnesses()）在这份登记上补出每个框架被哪些评测使用；测试替换这一个函数。
    """
    return [dict(name=name, harness=declared.harness, label=declared.label)
            for name in registered_harnesses() for declared in (harness_profile(name),)]


def adapters():
    """源码里声明的全部评测适配器，每项 {"benchmark", "module", "class", "builtin"}（见 env_interface.registry.declared）。测试替换这一个函数。"""
    return declared_adapters()


def adapter_failures():
    """写好了但加载不了的评测适配器，每项 {"benchmark", "module", "class", "error"}（见 env_interface.registry.failures）。测试替换这一个函数。"""
    return failed_adapters()


def suite_files(benchmark: str):
    """评测在评测中心另存的自定义题集，每个是一份 JSON（文件名就是题集编号），按文件名从新到旧；没有时是空列表。

    位置由统一环境接口声明（env_interface.core.layout 的 suites_dir）：<项目根>/benchmarks/<评测>/output/suites/。
    评测用 suites() 发布的只读题集不在这里，问 project.api.suites()。
    这里只读；写题集在 evaluation/catalog.py 的 store_suite。
    """
    from env_interface.core import layout

    return sorted(layout.suites_dir(ROOT, benchmark).glob('*.json'), reverse=True)
