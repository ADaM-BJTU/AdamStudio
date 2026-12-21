"""SWE-bench Pro v2 适配器子包的导出。

SWEBenchProAdapter 是统一接口的实现，registry.EnvInterface 按 registry.BUILTIN 里登记的名字导入它；
SWEBenchProService 管分支、验收与提交，SWEBenchProTask 是任务基类，DefaultTask 是没有自定义逻辑时的默认题包。
题包的 task.py 继承 DefaultTask：覆写 fragments()（这组参数用哪些题面片段）和 overlays()（用哪些文件覆盖原题）。

写题包时涉及的目录都在 benchmarks/swe-bench-pro-v2/ 下：

    task-packages/tasks/<题号>/     题包源码：manifest.json、task.py、acceptance.json，以及题面片段、补丁样本和 contract 覆盖文件
    datasets/v2/tasks/<实例名>/     上游只读原题：task.toml、instruction.md、tests/、solution/、environment/
    task-packages/branches/<分支>/  物化出来的分支
    output/runs/<run_id>/           运行记录 run.json，原生输出在 generate/ 与 native/ 下
"""
from .adapter import SWEBenchProAdapter
from .service import DefaultTask, SWEBenchProService, SWEBenchProTask

__all__ = ["DefaultTask", "SWEBenchProAdapter", "SWEBenchProService", "SWEBenchProTask"]
