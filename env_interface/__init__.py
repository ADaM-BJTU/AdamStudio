"""AdamHarness 统一环境接口器的包入口：只负责导出统一协议的类型和全局 api，本身没有任何逻辑。

"统一环境接口"把各评测（Terminal-Bench 2.1、SkillsBench v1.1、WorkBuddy 等）和各执行框架接成同一套调用：
描述题目、校验参数、生成分支、验收、提交运行、查询状态。
依赖只能向右：
env_studio（编辑器与评测中心）→ env_interface（本包）→ harnesses、tools、benchmarks/<评测>/ 的运行时。

调用方常用的两个入口，都在 _EXPORTS 里：
- api：registry 模块导入时建好的 EnvInterface 实例，是 Python 调用和命令行共用的入口；
- TaskSpec、BranchRecord 等：manifest.json 和 branch.json 对应的 Pydantic 模型，定义在 spec 包。

例：from env_interface import api 之后，api.list_benchmarks() 的第一项是

    {'benchmark': 'terminal-bench-2.1', 'label': 'Terminal-Bench 2.1', 'task_count': 23,
     'capabilities': ['list', 'describe', 'preview', 'compose', 'materialize', ...]}

顶层导出采用按需延迟导入，避免子评测独立虚拟环境加载 bridge 模块时触发 pydantic/yaml 依赖。
做法：import env_interface 只执行本文件，不导入任何子模块，也不构造 api；第一次访问某个名字时才由下面的 __getattr__ 导入它所在的子模块。
子模块之间（registry、spec、protocol、core）仍是普通的直接导入。
"""
from importlib import import_module

# 顶层名字 → (子模块, 属性)。
# 对外承诺的名字只有这张表里的；__all__ 由它算出，加导出只需在这里加一行。
_EXPORTS: dict[str, tuple[str, str]] = {
    "BenchmarkAdapter": (".protocol", "BenchmarkAdapter"),
    "InterfaceError": (".protocol", "InterfaceError"),
    "BranchService": (".core", "BranchService"),
    "TaskPackage": (".core", "TaskPackage"),
    "EnvInterface": (".registry", "EnvInterface"),
    "api": (".registry", "api"),
    "BranchRecord": (".spec", "BranchRecord"),
    "Dimension": (".spec", "Dimension"),
    "Option": (".spec", "Option"),
    "Preset": (".spec", "Preset"),
    "TaskSpec": (".spec", "TaskSpec"),
    "VariantSpec": (".spec", "VariantSpec"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str):
    """按名字延迟导入顶层公开符号。

    例：第一次执行 from env_interface import TaskSpec 时，
      按 _EXPORTS['TaskSpec'] = ('.spec', 'TaskSpec') 导入 env_interface.spec、取它的 TaskSpec，并写进本模块的 globals()。
    之后再访问 TaskSpec 直接命中模块属性，不再进入这个函数。

    name 不在 _EXPORTS 里时抛 AttributeError（Python 对缺失属性的常规行为）。
    __all__ 是 _EXPORTS 的键，所以 from env_interface import * 会逐个触发这个函数，把 protocol、core、spec、registry 四个子模块都加载起来。
    """
    if name in _EXPORTS:
        module_name, attr_name = _EXPORTS[name]
        value = getattr(import_module(module_name, __name__), attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
