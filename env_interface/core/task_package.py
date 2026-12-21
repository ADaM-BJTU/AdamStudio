"""单题任务基类：封装 TaskSpec 清单、原题路径、参数校验与分支生命周期约定。

TaskPackage 把"一道题"需要的东西放在一个对象里：清单（TaskSpec，来自 manifest.json）、上游只读原题目录（source），
  以及三个由评测实现的行为——instruction（按参数渲染题面）、generate（把分支生成到给定目录）、acceptance（验收）。
上游是 core.branch_service.BranchService：它用 package(task_id) 拿到这个对象，再调用这三个行为。

分支（branch）：在原题上按参数组合出来的变体。
generate 收到的 directory 是一个临时目录（branches/.build-*/<branch_id>/），
  BranchService 在生成完成后把它整体挪到 branches/<branch_id>/。
所以 generate 只管往 directory 里写文件，不需要处理"目标已存在"或"上次写了一半"的情况。

以 SkillsBench 为例（adapters/skillsbench/service.py 的 SkillsBenchTask）：package_dir 是任务包目录 benchmarks/skillsbench-v1.1/task-packages/tasks/<题目 ID>/（里面有 manifest.json、plugin.ts、rules.py），
  source 是评测题库里的原题目录 benchmarks/skillsbench-v1.1/skillsbench/tasks/<题目 ID>/（里面有 task.md）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ..spec.schema import TaskSpec


class TaskPackage(ABC):
    """将一个任务的清单（TaskSpec）、题库路径和分支生成/验收行为放在同一对象中。

    评测继承它并实现三个抽象方法（instruction、generate、acceptance）；normalize 和 original_instruction 有通用实现，
      原题的题面不是 instruction.md 时覆写后者（SkillsBench 读的是 task.md）。
    """

    def __init__(self, manifest: dict[str, Any] | TaskSpec, source: str | Path):
        """绑定题目清单（支持原始字典或 TaskSpec）与上游只读原题目录。

        传 TaskSpec 时直接用它，self.manifest 取 to_manifest() 的紧凑字典；传字典时先校验成 TaskSpec，self.manifest 保留传入的原字典（评测加的顶层字段也在，
          例如 Terminal-Bench 的 run_defaults）。
        source 是原题目录，只读不改：分支总是从它重新生成。
        """
        if isinstance(manifest, TaskSpec):
            self.spec = manifest
            self.manifest = manifest.to_manifest()
        else:
            self.spec = TaskSpec.model_validate(manifest)
            self.manifest = dict(manifest)
        self.source = Path(source)

    def normalize(self, selection: dict[str, Any] | None) -> dict[str, Any]:
        """按 TaskSpec 补齐默认值并校验参数类型与值域；不合法时抛 ValueError。"""
        return self.spec.normalize(selection)

    def original_instruction(self) -> str:
        """从题库读取原题题面：默认读 source/instruction.md。"""
        return (self.source / "instruction.md").read_text(encoding="utf-8")

    @abstractmethod
    def instruction(self, params: dict[str, Any]) -> str:
        """按配置返回题面，供预览和生成分支共用。

        params 是补全后的完整参数。
        BranchService.preview() 把返回值放进结果的 instruction，BranchService._build() 把同一个返回值写进 branch.json 的 instruction。
        """

    @abstractmethod
    def generate(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """生成本评测可运行的任务分支，返回用于展示的输入统计。

        把这道题在 params 这组参数下可运行的目录完整写到 directory 里（题面、environment/ 等）。
        directory 是 BranchService 准备好的空临时目录，generate 不要往别处写，也不要改 source。
        返回值原样记进 branch.json 的 facts：SkillsBench 的默认题包（DefaultTask）返回 {}；Terminal-Bench 的分支记录里 facts 是 {'runtime': {...}, 'layers': [...], 'suite_version': ...} 这样的构建统计。
        """

    @abstractmethod
    def acceptance(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """用参考产物或 Oracle 检查分支可用性与评分规则，返回验收结果。

        directory 是物化后的分支目录，params 是它的参数。
        返回的字典要能说明是否通过：BranchService.acceptance() 把它写进 acceptance.json，
          BranchService.branches() 读其中的 passed 作为 accepted。
        例：SkillsBench 的验收报告是 {'method': 'benchflow-oracle', 'passed': True, 'reward': 1.0, 'exit_code': 0, 'tests': {'passed': 4, 'failed': 0, 'tests': 4}, ...}。
        """
