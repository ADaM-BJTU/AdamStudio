"""多评测调度器：一张登记表加一个全局 api，把"评测名"分派给该评测的适配器。
Python 调用与命令行共用它。

位置：上游是 env_studio 后端和 __main__.py 的命令行，
  它们只经由这里调用；下游是 adapters/ 下各评测的适配器（实现 protocol.BenchmarkAdapter）和 editor/ 的参数校验。
本模块不认识任何一道题：题目清单在 <项目根>/benchmarks/<评测>/task-packages/tasks/<题目 ID>/manifest.json，由适配器去读。

内置适配器在 BUILTIN 登记，每项是 "adapters 下的模块名.类名"。
adapters/ 下其余声明了 benchmark_id 的适配器不用登记，自动接在它们后面（见 _entries）：接入一个评测只是往 adapters/ 里加一个子包，不改本文件，
  本文件不带本地改动，跟着版本更新时就不会冲突。
导入本模块时执行一次 api = EnvInterface()：
按登记顺序逐个实例化适配器（先 BUILTIN，后自动登记的），再追加工作台登记的标准文本题。
登记顺序贯穿到底，api.list_benchmarks() 返回：

    [{'benchmark': 'terminal-bench-2.1', 'label': 'Terminal-Bench 2.1', 'task_count': 23, ...},
     {'benchmark': 'skillsbench-v1.1', 'label': 'SkillsBench v1.1', 'task_count': 63, ...},
     {'benchmark': 'workbuddy', 'label': 'WorkBuddy', 'task_count': 40, ...}]

_adapters 是按插入顺序保存的字典（先 BUILTIN 和自动登记的适配器，后文本题），list_benchmarks() 和 list_tasks() 都按这个顺序输出。
评测中心的题包列表取自 list_tasks()；没有链接或最近访问记录时它打开列表的第一项，也就是第一项登记的评测。

登记表不是只在启动时读一次：EnvInterface 在列出评测、找不到某个评测时会对照磁盘上的 BUILTIN、adapters/ 下新出现的适配器和各适配器子包的源码（EnvInterface._sync），
新登记的适配器当场加载，源码改过的重新加载，不再登记的移除。
所以服务运行中接入一个评测（把适配器子包放进 adapters/）不用重启进程；加载不了的原因由 failures() 报出来。

约定：
- 带参数的接口先在这里处理 preset：_resolve_preset 展开预设的参数，再叠加调用方给的 selection；
  这一步之后适配器只收到一个完整的 selection。
- 这里不做兜底：适配器没有实现的方法由 protocol.BenchmarkAdapter 的默认实现抛 InterfaceError。
"""
from __future__ import annotations

import ast
from importlib import import_module
from pathlib import Path
import sys
import threading
from typing import TYPE_CHECKING, Any

from .editor import load_variants, validate_plan
from .protocol import BenchmarkAdapter, InterfaceError
from .spec.schema import TaskSpec

if TYPE_CHECKING:
    from .spec.runs import RunProfile

# 仓库根目录：本文件是 <项目根>/env_interface/registry.py，上两级就是项目根。
# 题库、output/ 都从这里往下算。
REPO_ROOT = Path(__file__).resolve().parent.parent
#: 内置适配器（adapters 下的模块名与类名）。
#: 登记顺序即展示顺序，首项是评测中心默认打开的评测。
#: 这里只列随包发布的评测：接入评测不改这一行，adapters/ 下其余声明了 benchmark_id 的适配器自动接在后面（见 _entries）。
BUILTIN = ("terminal_bench.TerminalBench21Adapter", "skillsbench.SkillsBenchAdapter", "workbuddy.WorkBuddyAdapter", "tau2bench.Tau2BenchAdapter", "swebench_pro.SWEBenchProAdapter", "automationbench.AutomationBenchAdapter")
#: 适配器子包所在的包；登记项 "模块名.类名" 的模块名拼在它后面。
ADAPTER_PACKAGE = f"{__package__}.adapters"
#: adapters/ 目录；按子包里的源码文件判断一个适配器改没改过。
ADAPTERS = Path(__file__).resolve().parent / "adapters"

#: 上一次从磁盘读到的 BUILTIN，和读它时本文件的标记（修改时间、大小）；文件没改就不再解析。
_read: dict[str, Any] = {'stamp': None, 'paths': BUILTIN}
#: 上一次扫 adapters/ 时记下的自动登记项（见 _extra_paths），和扫它时 adapters/ 的源码标记；源码没改就不再扫。
_extra: dict[str, Any] = {'stamp': None, 'paths': ()}


def _builtin():
    """磁盘上此刻的 BUILTIN，按文件里的先后；本文件改过就重新读一遍，没改用上一次读到的。

    返回 None 表示文件这会儿解析不了（正在改、有语法错误），调用方保持现状。
    例：随包发布的评测在 BUILTIN 里增删一行并存盘，下一次调用返回的元组就跟着变，进程不用重启。
    """
    file = Path(__file__)
    try:
        info = file.stat()
    except OSError:
        return tuple(_read['paths'])
    stamp = (info.st_mtime_ns, info.st_size)
    if _read['stamp'] != stamp:
        try:
            tree = ast.parse(file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        paths = tuple(item.value for node in tree.body
                      if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'BUILTIN' for t in node.targets)
                      and isinstance(node.value, ast.Tuple)
                      for item in node.value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str))
        _read.update(stamp=stamp, paths=paths)
    return tuple(_read['paths'])


def _stamp(module):
    """适配器子包的源码标记：包里每个 .py 的（相对路径、修改时间、大小）；文件新增、删除、改写都会让它变化。

    例：adapters/skillsbench/ 下有 __init__.py、adapter.py、service.py 时，返回三项的元组，
      每项形如 ('skillsbench/adapter.py', 1797600000000000000, 9173)。
    适配器是单个文件 adapters/<模块名>.py 时，就是这一文件的标记。
    """
    folder = ADAPTERS / module
    files = sorted(p for p in folder.rglob('*.py') if '__pycache__' not in p.parts) if folder.is_dir() else [folder.with_suffix('.py')]
    return tuple((str(p.relative_to(ADAPTERS)), p.stat().st_mtime_ns, p.stat().st_size) for p in files if p.exists())


def _folder_stamp():
    """整个 adapters/ 目录的源码标记：每个适配器子包的（目录名, _stamp），按目录名排起来的元组。

    新增子包、增删改子包里的文件都会让它变化，所以它没变就不必再扫一遍 adapters/ 找新出现的适配器。
    例：adapters/ 下只有 sample 一个子包时是 (('sample', (('sample/adapter.py', 1797600000000000000, 9173),)),)。
    """
    names = sorted(p.name for p in ADAPTERS.iterdir() if p.is_dir() and not p.name.startswith('_')) if ADAPTERS.is_dir() else []
    return tuple((name, _stamp(name)) for name in names)


def _extra_paths():
    """BUILTIN 之外、adapters/ 下声明了 benchmark_id 的适配器，每项 "模块名.类名"，按名字排序。

    adapters/ 的源码标记（_folder_stamp）和上一次一样时直接返回上一次扫到的；变了才重新读一遍源码（不导入、不执行任何适配器）。
    多个自动登记的适配器按 "模块名.类名" 排序，排在 BUILTIN 之后，顺序只由目录名决定。
    子包里有文件读不出来（正在改、有语法错误）时，这个子包上一次扫到的登记项先留着：加载时会把真正的错误报出来（failures），
      之前加载成功的实例接着用；这时把登记项去掉的话，评测只会从清单里悄悄消失，看不出原因。
    例：adapters/sample/adapter.py 里有 class SampleAdapter 且 benchmark_id = "sample" 时，返回里有一项 'sample.SampleAdapter'。
    """
    stamp = _folder_stamp()
    if _extra['stamp'] != stamp:
        found, builtin, broken = _sources()
        paths = {f"{module}.{name}" for _, module, name in found if f"{module}.{name}" not in builtin}
        paths |= {path for path in _extra['paths'] if path.rpartition(".")[0] in broken}
        _extra.update(stamp=stamp, paths=tuple(sorted(paths)))
    return tuple(_extra['paths'])


def _entries():
    """磁盘上此刻的全部登记项：先 BUILTIN（按文件里的先后），后 _extra_paths()。

    返回 None 表示本文件这会儿解析不了（正在改、有语法错误），调用方保持现状。
    """
    builtin = _builtin()
    if builtin is None:
        return None
    return tuple(builtin) + _extra_paths()


def _resolve_preset(spec: TaskSpec, preset: str | None, selection: dict[str, Any] | None) -> dict[str, Any]:
    """若指定 preset，先展开 manifest 预设参数再叠加 selection 覆写；未指定时返回 selection 的副本。

    预设（preset）是题目 manifest.json 里 presets 列表的一项：一组起好名字的参数。
    例：SkillsBench 的 econ-detrending-correlation 有预设 hard-final，params 是
    {'skill': 'removed', 'environment_note': 'misleading', 'input_revision': 'once',
     'feedback': 'disturb-final-3'}。于是 _resolve_preset(spec, 'hard-final', {'skill': 'bundled'}) 返回

        {'skill': 'bundled', 'environment_note': 'misleading', 'input_revision': 'once',
         'feedback': 'disturb-final-3'}

    selection 里的同名维度覆盖预设，其余取预设（写法是 {**预设, **selection}，后者优先）。

    preset 不在 spec.preset_map 里时抛 ValueError，消息列出这道题的全部可选预设。
    """
    params = dict(selection or {})
    if not preset:
        return params
    if preset not in spec.preset_map:
        raise ValueError(f"题目 {spec.id} 不存在预设 {preset!r}（可选：{sorted(spec.preset_map)}）")
    return {**spec.preset_map[preset].params, **params}


def _sources():
    """只读源码（不导入、不执行任何适配器）取出三样，给 declared() 和 _extra_paths() 用：

    - adapters/ 各子包里声明了 benchmark_id 的类，每项 (benchmark_id, 模块名, 类名)；
    - 本文件 BUILTIN 里登记的项，每项是 "模块名.类名"；
    - 有源码文件解析不了的子包名（还在编写、有语法错误），每个是模块名。

    读的是磁盘上此刻的文件：接入过程中适配器可能刚写好，登记也可能刚改过，运行中的模块里都还看不到。
    解析不了的文件跳过，所以其中的类这一会儿看不见；本文件解析不了时当作 BUILTIN 是空的。
    """
    found, broken = [], set()
    for folder in sorted(ADAPTERS.iterdir()) if ADAPTERS.is_dir() else []:
        if not folder.is_dir() or folder.name.startswith("_"):
            continue
        for file in sorted(folder.glob("*.py")):
            try:
                tree = ast.parse(file.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, ValueError):
                broken.add(folder.name)
                continue
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                for statement in node.body:
                    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
                    for target in targets:
                        value = statement.value
                        if isinstance(target, ast.Name) and target.id == "benchmark_id" and isinstance(value, ast.Constant) and isinstance(value.value, str):
                            found.append((value.value, folder.name, node.name))
    return found, list(_builtin() or ()), broken


def declared() -> list[dict[str, Any]]:
    """源码里声明的全部评测适配器；给"接入评测"的进度清单用。

    返回每项 {"benchmark", "module", "class", "builtin"}：写进 adapters/ 并声明了 benchmark_id 就算登记，不用再做什么；
    builtin 表示它是随包发布的内置评测、写在 BUILTIN 里。
    登记了不等于加载成功：加载不了的适配器在 failures() 里。
    例：adapters/sample/adapter.py 里有 class SampleAdapter 且 benchmark_id = "sample" 时，其中一项是
      {"benchmark": "sample", "module": "sample", "class": "SampleAdapter", "builtin": False}。
    """
    found, builtin, _ = _sources()
    return [dict(benchmark=benchmark, module=module, **{"class": name}, builtin=f"{module}.{name}" in builtin)
            for benchmark, module, name in found]


def pending() -> list[dict[str, Any]]:
    """declared() 里当前 api 还没有加载的那一部分，也就是写了但加载不起来的适配器。"""
    live = {row["benchmark"] for row in api.list_benchmarks()}
    return [row for row in declared() if row["benchmark"] not in live]


def failures() -> list[dict[str, Any]]:
    """全局 api 里登记了但加载不了的适配器（EnvInterface.failures）。"""
    return api.failures()


class EnvInterface:
    """统一管理多个评测后端的环境接口器。

    一个实例持有一张 {benchmark_id: 适配器} 的表；自身的每个方法都是"找到适配器、处理掉与评测无关的参数（preset、plan）、再转给适配器"。
    version 是协议版本标识。
    """

    version = "env-interface-v1"

    def __init__(self, repo_root: Path = REPO_ROOT):
        """按登记顺序注册适配器（先 BUILTIN，后 adapters/ 下自动登记的），再加载工作台接入的标准文本题。

        登记项形如 'terminal_bench.TerminalBench21Adapter'：最后一个点之前是 adapters/ 下的模块名，之后是类名，类从这个子包的 __init__ 里取（见 _load）。
        适配器在构造时拿到 repo_root，题库和输出目录的位置由它们自己据此计算。
        这些适配器的加载和之后的同步都走 _sync。

        标准文本题（adapters/text_tasks.py 的 registered()）来自 <项目根>/benchmarks/.studio-registered/*.json：
        登记文件里记下的题目指纹与磁盘上的一致才启用；benchmark_id 与已注册评测相同的跳过，不覆盖内置适配器。
        """
        self.repo_root = Path(repo_root)
        self._adapters: dict[str, BenchmarkAdapter] = {}
        # 每个登记项加载时的情况：源码标记、实例（加载失败时是上一次的实例或 None）、失败原因（没有就是 None）。
        self._loaded: dict[str, tuple[tuple, BenchmarkAdapter | None, str | None]] = {}
        self._lock = threading.Lock()
        self._sync()
        from .adapters.text_tasks import registered
        for adapter in registered(self.repo_root):
            if adapter.benchmark_id not in self._adapters:
                self.register(adapter)

    def _load(self, path, reload):
        """按登记项导入适配器子包并建一个实例。

        reload 为真（这个登记项的源码改过了）时先把这个子包从 sys.modules 里拿掉，让这次从磁盘重新读。
        第一次加载不拿：别的代码可能已经导入过这个子包，拿掉再导入会得到另一份模块，
        两边的类不是同一个对象，isinstance 和测试里的 patch 都对不上。
        例：源码改过之后 adapter('one') 给出的实例来自新导入的模块；重新导入之前拿到手的旧实例仍然能用，用的是改之前的代码。
        子包的 __init__ 里没有这个类时报 ImportError 并说明要导出它：登记项按 "子包名.类名" 取类，类写在子包的别的文件里时要在 __init__ 里导出。
        """
        module, _, name = path.rpartition(".")
        prefix = f"{ADAPTER_PACKAGE}.{module}"
        if reload:
            for key in [key for key in sys.modules if key == prefix or key.startswith(prefix + ".")]:
                del sys.modules[key]
        package = import_module(prefix)
        if not hasattr(package, name):
            raise ImportError(f"适配器子包 {module} 的 __init__.py 没有导出 {name}（在 __init__.py 里写一行 from .adapter import {name}）")
        return getattr(package, name)(self.repo_root)

    def _sync(self):
        """让适配器表跟上磁盘上的登记表：新登记的现在就加载，源码改过的重新加载，不再登记的移除。

        登记表是 _entries()：BUILTIN 加上 adapters/ 下其余声明了 benchmark_id 的适配器。
        服务运行中接入一个评测（把适配器子包放进 adapters/）因此不用重启进程：
        list_benchmarks()、list_tasks() 和找不到评测时的 adapter() 都先来这里同步一次。
        每个登记项的源码标记和加载时一样就什么都不做，所以平时每次调用只是看一眼文件的时间。
        重新加载只换登记表里的实例：重新导入之前就不经登记表、直接导入过这个子包的代码，手里仍是旧的模块（见 _load）。

        加载失败（还在写、有语法错误、缺依赖）不打断服务，原因记在 _loaded 里，由 failures() 报给"接入评测"的进度清单：
        这个登记项第一次加载就失败时，这个评测先不出现在表里；
        之前加载成功过、这次改坏了时，上一次的实例接着用。
        登记表本身解析不了（本文件正在改）时保持现状。

        例：服务启动后 adapters/ 里多了 sample 子包，下一次 list_benchmarks() 返回的末尾就多一项 {'benchmark': 'sample', ...}。
        测试里不经 __init__ 造出来的实例（EnvInterface.__new__，见 env_studio/backend/platform/project.py 的说明）没有加载状态，只认 register 进来的适配器，这里直接返回。
        """
        loaded = getattr(self, '_loaded', None)
        if loaded is None:
            return
        with self._lock:
            paths = _entries()
            if paths is None:
                return
            # 同步之前由登记表加载的评测；之后不再登记的要从表里去掉，不能当成后来单独 register 的留下来。
            before = {instance.benchmark_id for _, instance, _ in loaded.values() if instance is not None}
            builtin: dict[str, BenchmarkAdapter] = {}
            reloaded: set[str] = set()
            for path in paths:
                module = path.rpartition(".")[0]
                stamp = _stamp(module)
                known = loaded.get(path)
                if known is not None and known[0] == stamp:
                    if known[1] is not None:
                        builtin[path] = known[1]
                    continue
                # 这个子包已经由登记表加载过时按重新加载处理，哪怕这一项是第一次出现：子包已在 sys.modules 里，是上一次导入的那份，
                # 新加进子包的类从它里面取不到。同一个子包这一次同步里只清一次，后面的登记项直接用刚导入的那份。
                again = any(key.rpartition(".")[0] == module for key in loaded)
                try:
                    instance, error = self._load(path, again and module not in reloaded), None
                except Exception as exc:  # 适配器的代码什么错都可能抛，这里只负责不让它打断服务
                    instance, error = (known[1] if known else None), f"{type(exc).__name__}: {exc}"
                    # 服务日志里留一行，启动时就加载不了的适配器从这里能看出来。
                    print(f"适配器 {path} 加载失败：{error}", file=sys.stderr, flush=True)
                reloaded.add(module)
                loaded[path] = (stamp, instance, error)
                if instance is not None:
                    builtin[path] = instance
            for path in [path for path in loaded if path not in paths]:
                del loaded[path]
            # 先登记的评测排前面，和登记表里的顺序一致；文本题等后来单独 register 的排在后面，保持它们原有的先后。
            keep = set(before) | {adapter.benchmark_id for adapter in builtin.values()}
            others = [adapter for adapter in self._adapters.values() if adapter.benchmark_id not in keep]
            self._adapters = {adapter.benchmark_id: adapter for adapter in [*builtin.values(), *others]}

    def register(self, adapter: BenchmarkAdapter) -> None:
        """按 benchmark_id 注册评测适配器；同一个 benchmark_id 再注册一次会覆盖前一个。"""
        self._adapters[adapter.benchmark_id] = adapter

    def failures(self) -> list[dict[str, Any]]:
        """登记了但加载不了的适配器，每项 {"benchmark", "module", "class", "error"}；给"接入评测"的进度清单用。

        benchmark 取适配器源码里声明的 benchmark_id；源码这会儿读不出来（有语法错误）时取上一次加载成功的实例的，都没有才是 None。
        error 是异常的类型和消息。
        例：刚写好的适配器少了一个右括号时其中一项是
          {"benchmark": "sample", "module": "sample", "class": "SampleAdapter", "error": "SyntaxError: invalid syntax (adapter.py, line 12)"}。
        """
        names = {(row['module'], row['class']): row['benchmark'] for row in declared()}
        rows = []
        for path, (_, instance, error) in self._loaded.items():
            if error is None:
                continue
            module, _, name = path.rpartition('.')
            rows.append(dict(benchmark=names.get((module, name)) or (instance.benchmark_id if instance else None),
                             module=module, **{'class': name}, error=error[:300]))
        return rows

    def adapter(self, benchmark: str) -> BenchmarkAdapter:
        """按 benchmark_id 获取适配器；未注册时抛出 InterfaceError。

        找不到时先按磁盘上的登记表同步一次（刚登记、还没加载的评测因此马上能找到），还没有才报错。

        例：api.adapter('nope') 抛 InterfaceError，
          消息是"未知评测后端: nope（已注册: skillsbench-v1.1, terminal-bench-2.1, workbuddy）"，已注册的名字按字母序列出。
        命令行把它转成退出码 2。
        """
        if benchmark not in self._adapters:
            self._sync()
        if benchmark not in self._adapters:
            raise InterfaceError(f"未知评测后端: {benchmark}（已注册: {', '.join(sorted(self._adapters))}）")
        return self._adapters[benchmark]

    def list_benchmarks(self) -> list[dict[str, Any]]:
        """列出已注册评测的标识、展示名、能力列表与题数，按登记顺序。

        每项形如 {'benchmark': 'terminal-bench-2.1', 'label': 'Terminal-Bench 2.1', 'capabilities': ['list', 'describe', ...], 'task_count': 23}。
        label 取适配器的展示名，留空时回落为 benchmark_id。
        评测中心在这份列表上按能力筛出可运行的评测，顺序不变。
        先按磁盘上的登记表同步一次（_sync），所以服务运行中新登记的评测也在里面。
        """
        self._sync()
        return [{"benchmark": bid, "label": adp.label or bid, "capabilities": list(adp.capabilities),
                 "task_count": len(adp.list_tasks())} for bid, adp in self._adapters.items()]

    def list_tasks(self, benchmark: str | None = None) -> list[dict[str, Any]]:
        """列出任务包摘要清单（可按 benchmark 过滤）。

        每行由适配器决定。
        Terminal-Bench 的一行是 {'benchmark': 'terminal-bench-2.1', 'task_id': 'cancel-async-tasks', 'title': '异步任务取消', 'description': ..., 'layers': ['feedback', 'initial_state', 'interaction'], 'parameter_count': 9}。

        指定 benchmark 时原样返回该适配器的 list_tasks()。
        不指定时把各评测的清单按登记顺序首尾相接，不做整体排序：每个评测保持自己的顺序（三个内置评测都按题目目录名列出），同一评测的题连在一起。
        不指定时先按磁盘上的登记表同步一次（_sync），服务运行中新接入的评测因此出现在环境编辑器的目录里。
        评测中心的 /api/packages 就是在这份列表的每一行上补一个 benchmark_label。
        """
        if benchmark:
            return self.adapter(benchmark).list_tasks()
        self._sync()
        return [item for adp in self._adapters.values() for item in adp.list_tasks()]

    def describe(self, benchmark: str, task_id: str) -> dict[str, Any]:
        """返回指定题目的完整 manifest 字典。

        这是适配器 describe() 的结果，在 manifest.json 之上多一个 benchmark 字段；评测可以附加自己的字段，
          例如 Terminal-Bench 会加上 native_run（原题 task.toml 的 agent 段，如 {'timeout_sec': 900.0}）。
        """
        return self.adapter(benchmark).describe(task_id)

    def spec(self, benchmark: str, task_id: str) -> TaskSpec:
        """读取并经 Pydantic 校验返回 TaskSpec（或其评测子类）对象。

        例：api.spec('terminal-bench-2.1', 'nginx-request-logging') 得到的是 TerminalBenchTaskSpec；
        manifest 里 run_defaults、native_run 这些评测自定义字段也保留在对象上。
        """
        return self.adapter(benchmark).load_spec(task_id)

    def compose(self, benchmark: str, task_id: str | None = None, selection: dict[str, Any] | None = None, *, preset: str | None = None, plan_path: str | Path | None = None, parent_branch_id: str | None = None) -> dict[str, Any] | list[dict[str, Any]]:
        """校验单组参数或 `--plan` 批量方案列表（不写磁盘）。

        给了 plan_path（方案列表文件，JSON 或 YAML；'-' 表示标准输入）时走批量：每条方案是一个 VariantSpec，交给 editor.validate_plan 逐条校验，返回列表，
          每项是 compose 结果加上 variant（方案里的 name）和 reason。
        单组时 task_id 必填，preset 先经 _resolve_preset 展开。

        例：api.compose('skillsbench-v1.1', 'econ-detrending-correlation', preset='hard-final') 返回
        {'benchmark': ..., 'task_id': ..., 'params': {四个维度的完整取值}, 'layers': {四层各自的参数},
        'changes': {相对原题改了什么}, 'comparability': {'comparable_to_parent': True, 'breaking_dims': []}}。
        参数不合法时抛 ValueError 或 InterfaceError，消息可以直接显示给用户，例如"组合冲突：input_revision='once'
        要求 feedback 满足 'disturb*'，当前为 'off'"。
        """
        if plan_path:
            return validate_plan(lambda tid: self.spec(benchmark, tid), load_variants(plan_path), task_id=task_id)
        if not task_id:
            raise InterfaceError("未使用 --plan 时必须指定 task_id")
        params = _resolve_preset(self.spec(benchmark, task_id), preset, selection)
        return self.adapter(benchmark).compose(task_id, params, parent_branch_id=parent_branch_id)

    def preview(self, benchmark: str, task_id: str, selection: dict[str, Any] | None = None, *, preset: str | None = None) -> dict[str, Any]:
        """校验参数或预设并预览最终题面与可比性（不写磁盘）。

        返回 compose() 的那几个键，再加 instruction：按这组参数渲染出来的题面正文。
        """
        return self.adapter(benchmark).preview(task_id, _resolve_preset(self.spec(benchmark, task_id), preset, selection))

    def materialize(self, benchmark: str, task_id: str, selection: dict[str, Any] | None = None, name: str | None = None, experiment: dict[str, Any] | None = None, parent_branch_id: str | None = None, *, preset: str | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """生成可运行的任务分支目录并写入 branch.json。

        指定 preset 时：参数按 _resolve_preset 展开；分支名未指定（name 为空）时用预设 id，
          所以 api.materialize('skillsbench-v1.1', 'econ-detrending-correlation', preset='hard-final') 生成的分支目录是 branches/econ-detrending-correlation-hard-final。
        recipe 记录"这个分支怎么来的"：有 preset 时先写入
        {'preset': <预设 id>}，再叠加调用方给的 recipe。
        """
        params = _resolve_preset(self.spec(benchmark, task_id), preset, selection)
        meta = {"preset": preset, **(recipe or {})} if preset else dict(recipe or {})
        return self.adapter(benchmark).materialize(task_id, selection=params, name=name or preset, experiment=experiment, parent_branch_id=parent_branch_id, recipe=meta)

    def list_branches(self, benchmark: str, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出已生成的任务分支摘要（可按 task_id 过滤）。

        每项形如 {'benchmark': ..., 'branch_id': 'econ-detrending-correlation-hard-final', 'task_id': ..., 'params': {...}, 'changes': {...}, 'accepted': True, 'created_at': ..., 'path': ...}。
        accepted 来自分支目录里的 acceptance.json，没有验收过时是 None。
        """
        return self.adapter(benchmark).list_branches(task_id)

    def update(self, benchmark: str, branch_id: str, selection: dict[str, Any] | None = None, *, preset: str | None = None, replace: bool = False, experiment: dict[str, Any] | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """从只读原题干净重建并替换已有分支（指定 preset 时自动整体替换）。

        不指定 preset：selection 叠在分支现有参数之上，只改给出的维度。
        指定 preset：先读出分支所属的原题（adp.service.get_branch），在该原题的清单里展开预设，并令 replace=True——预设是一组完整的参数，分支上与预设无关的旧取值不应保留。
        """
        adp = self.adapter(benchmark)
        params = dict(selection or {})
        if preset:
            old = adp.service.get_branch(branch_id)
            params, replace = _resolve_preset(self.spec(benchmark, old["task_id"]), preset, params), True
        return adp.update(branch_id, params, replace=replace, experiment=experiment, recipe=recipe)

    def delete(self, benchmark: str, branch_id: str) -> dict[str, Any]:
        """安全删除指定分支目录。

        "安全"由适配器保证（core.branch_service.BranchService.delete）：branch_id 必须是合法标识，不能带路径分隔符，所以删不到 branches 目录之外。
        """
        return self.adapter(benchmark).delete(branch_id)

    def acceptance(self, benchmark: str, branch_id: str) -> dict[str, Any]:
        """对指定分支运行验收并保存报告。

        验收不经过模型：用参考产物或 Oracle 检查分支可用、评分规则可用，报告写进分支目录的 acceptance.json。
        """
        return self.adapter(benchmark).acceptance(branch_id)

    def run(self, benchmark: str, branch_id: str, config: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交分支评测（config 支持 `dry_run: true`）；slot 是并发槽位编号。

        config 原样交给适配器，各评测接受的键不同（SkillsBench 只认 dry_run；Terminal-Bench 还认执行框架、模型、预算等），越界的键由适配器报错。
        dry_run=True 时不启动评测，只写一条状态为 planned 的运行记录并返回，其中带 command 字段列出本来要执行的命令。

        slot 取 0 到 max_concurrency - 1，由评测中心并发提交时分配；适配器把它转交执行器去选互斥锁。
        Terminal-Bench 用环境变量 TB21_STUDIO_SLOT 传给任务包子进程：槽位 0 与普通命令行共用 evaluation.lock，其余槽位各用 evaluation-<槽位>.lock。
        """
        return self.adapter(benchmark).run(branch_id, config, slot=slot)

    def status(self, benchmark: str, run_id: str) -> dict[str, Any]:
        """查询指定 run_id 的运行状态与原生评分。

        返回评测 output/ 下这次运行的 run.json（格式见 core.runs.create_run）。
        Terminal-Bench 的记录里 status 是 queued、preparing、running、completed、error、planned 之一，results 是每个原生试次的评分。
        运行记录不存在时抛 FileNotFoundError，命令行转成退出码 2。
        """
        return self.adapter(benchmark).status(run_id)

    def run_profiles(self, benchmark: str) -> list[RunProfile]:
        """返回评测声明的执行框架、模型、预算与凭据，每项是一个 spec.runs.RunProfile。

        评测没有声明时抛 InterfaceError（"<评测> 尚未声明 run_profiles"）。
        """
        return self.adapter(benchmark).run_profiles()

    def results(self, benchmark: str, run_id: str) -> list[dict[str, Any]]:
        """按统一形状返回一次运行的试次。

        默认实现把 status() 的记录交给 core.runs.trials()：Terminal-Bench 的记录里有 results 列表，逐项整理；
        只有单条记录的评测合成一个试次。
        每项只含可公开的字段（trial、reward、error、steps、tool_calls、token 数、起止时间、receipts、tests）和 passed（reward 等于 1 为 True，
          出错或没有评分为 None）。
        """
        return self.adapter(benchmark).results(run_id)

    def suites(self, benchmark: str) -> list[dict[str, Any]]:
        """评测发布的只读题集：至少含 id 和 pairs；pairs 的每一项是一道题的一个分支（task、branch）及其分组（group）。"""
        return self.adapter(benchmark).suites()

    def guides(self, benchmark: str) -> list[dict[str, Any]]:
        """评测为分支提供的说明条目，按展示顺序排列；评测没有提供时返回空列表。"""
        return self.adapter(benchmark).guides()

    def instructions(self, benchmark: str, branch_id: str) -> dict[str, str]:
        """返回分支实际发布的题面（variant）及其原题题面（original），两个字符串。"""
        return self.adapter(benchmark).instructions(branch_id)

    def trials(self, benchmark: str, task_id: str) -> list[dict[str, Any]]:
        """一道题的历史原生试次索引（id / date / branch / trial / reward），由 core.traces.choices 产出。"""
        return self.adapter(benchmark).trials(task_id)

    def trial_summary(self, benchmark: str, task_id: str, trace_id: str) -> dict[str, Any]:
        """一个历史试次的工具调用统计（call_count / tools / last_tools），由 core.traces.summary 产出。"""
        return self.adapter(benchmark).trial_summary(task_id, trace_id)

    def trial_tools(self, benchmark: str, run_id: str, trial: str) -> list[str]:
        """一次运行里某个试次的工具名序列；评测不提供轨迹时抛 ValueError。"""
        return self.adapter(benchmark).trial_tools(run_id, trial)

    def trial_transcript(self, benchmark: str, run_id: str, trial: str) -> list[dict[str, Any]]:
        """一次运行里某个试次的完整轨迹（句子序列），给助手读全轨用；评测不提供轨迹时抛 ValueError。"""
        return self.adapter(benchmark).trial_transcript(run_id, trial)

    def trial_artifacts(self, benchmark: str, run_id: str, trial: str) -> dict[str, Any]:
        """一次运行里某个试次的产物文件名、相对目录和启动问题诊断；评测不提供时返回空字典。"""
        return self.adapter(benchmark).trial_artifacts(run_id, trial)


# 全局入口：导入本模块即建好。
# 命令行（__main__.py）和 env_studio 后端都用这一个实例。
api = EnvInterface()
