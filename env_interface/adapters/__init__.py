"""各评测的适配器子包。
这里不导入任何子包，只充当命名空间。

- 登记不经过这里：放进本目录、在子包 __init__ 里导出的适配器类按"子包名.类名"自动登记（随包发布的评测在 registry.BUILTIN 里定顺序），
    registry.EnvInterface 用 import_module 按需导入；标准文本题的 text_tasks 也由 registry 与 env_studio 的接入接口显式导入。
    接入评测不改 registry.py：它随版本更新，本地改过会在更新时冲突。
- 后台 worker 用 `python -B -m env_interface.adapters.<子包>.worker` 启动，`-m` 会先执行本文件。
  这里一旦导入子包，每个评测的 worker 都会连带加载其他评测的适配器和它们的依赖；某个评测的依赖缺失或导入出错，其他评测的 worker 也起不来。
- 需要对外导出的符号由各子包自己的 __init__ 提供，例如题包的 task.py 从 env_interface.adapters.skillsbench 导入 DefaultTask。
"""
