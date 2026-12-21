"""SkillsBench v1.1 适配器子包的导出。

SkillsBenchAdapter 是统一接口的实现，registry.EnvInterface 按 registry.BUILTIN 里登记的名字导入它；
SkillsBenchService 管分支与提交，SkillsBenchTask 是任务基类，DefaultTask 是没有自定义逻辑时的默认题包。
题包的 task.py 只需要 DefaultTask：继承它，覆写 generate 等方法。

写题包时涉及的目录都在 benchmarks/skillsbench-v1.1/ 下：

    task-packages/tasks/<题号>/     题包源码：manifest.json、task.py，以及按需的 plugin.ts / rules.py / notify.txt
    skillsbench/tasks/<题号>/       上游只读原题：task.md、environment/、verifier/、oracle/
    task-packages/branches/<分支>/  物化出来的分支
    output/runs/<run_id>/           运行记录 run.json，原生输出在 native/ 下
"""
from .adapter import SkillsBenchAdapter
from .service import DefaultTask, SkillsBenchService, SkillsBenchTask

__all__ = ["DefaultTask", "SkillsBenchAdapter", "SkillsBenchService", "SkillsBenchTask"]
