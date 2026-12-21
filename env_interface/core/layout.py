"""评测产物的布局：每个评测一个 output 目录，内部结构固定，这里是唯一出处。

上游是各评测的适配器（adapters/*/service.py 用它算运行目录）和评测中心（env_studio/backend/evaluation/ 的 center.py、catalog.py 用它算批次目录和题集目录）；本模块不依赖任何评测，
  只拼路径，不创建目录。

每个评测的全部生成物都在 <项目根>/benchmarks/<评测>/output/ 下，源码树里不放生成物。
这里约定的子目录：

    benchmarks/<评测>/output/
    ├── runs/<run_id>/               一次运行一个目录（runs_dir）
    ├── branches/<branch_id>/        生成的任务变体（branches_dir）
    ├── batches/<batch_id>/          Studio 批次的记录与分支冻结副本（batches_dir）
    └── suites/<suite_id>.json       Studio 保存的自定义题集（suites_dir）

五个函数只做路径拼接：repo_root 可以是 str 或 Path，返回的 Path 没有 resolve（不带符号链接解析），调用方需要时自己 resolve。
哪些评测实际用哪个目录由适配器决定：标准文本题（adapters/text_tasks.py）用 branches_dir 和 runs_dir；SkillsBench、WorkBuddy 用 runs_dir；三个内置评测的分支目录在各自的 task-packages/branches/ 下，
  由适配器自己指定，不经这里。
"""
from __future__ import annotations

from pathlib import Path


def output_dir(repo_root, benchmark) -> Path:
    """评测的全部生成物都在这里：<项目根>/benchmarks/<评测>/output。

    源码树里不放生成物。
    """
    return Path(repo_root) / 'benchmarks' / benchmark / 'output'


def runs_dir(repo_root, benchmark) -> Path:
    """一次 agent 运行一个目录：runs/<run_id>/。

    例如 SkillsBench 的运行记录在 benchmarks/skillsbench-v1.1/output/runs/run-20261216T174011-3012d576/run.json。
    这是现行的位置；有历史运行存放在别处的评测（Terminal-Bench、WorkBuddy）用适配器里声明的多个位置查找，见 runs.locate。
    """
    return output_dir(repo_root, benchmark) / 'runs'


def branches_dir(repo_root, benchmark) -> Path:
    """生成的任务变体：branches/<branch_id>/。

    目前只有标准文本题用它（TextService 在构造时把它交给 BranchService）。
    """
    return output_dir(repo_root, benchmark) / 'branches'


def batches_dir(repo_root, benchmark) -> Path:
    """Studio 批次的记录与分支冻结副本：batches/<batch_id>/。

    批次（batch）是评测中心一次提交的一批评测；冻结副本是该批次用的分支目录拷贝，之后的分支编辑不影响它。
    """
    return output_dir(repo_root, benchmark) / 'batches'


def suites_dir(repo_root, benchmark) -> Path:
    """Studio 保存的自定义题集：suites/<suite_id>.json。

    题集（suite）是分支的命名集合。
    评测自己发布的只读题集不在这里，由适配器的 suites() 给出。
    """
    return output_dir(repo_root, benchmark) / 'suites'
