"""AutomationBench 的统一接口适配器：把 registry.EnvInterface 的请求转给 AutomationBenchService。

registry.BUILTIN 按 "automationbench.AutomationBenchAdapter" 登记本类；评测中心只经过 registry.api 调用，不导入本模块。
本类声明：
- capabilities：list / describe / preview / compose / materialize / branches / update / delete / acceptance / run / status；
- trace_layout：原生试次轨迹在 output/ 下的位置（runs/*/native，轨迹文件 agent/trajectory.json；声明里用文件名部分）；
- run_profiles()：沿用评测自己的作业模板（native），模型取项目配置的求解模型，每题一次。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core import runs as core_runs
from ...core import traces
from ...protocol import BenchmarkAdapter
from ...spec.runs import RunProfile, native_profile
from .service import AutomationBenchService
from tools.records import read_json


class AutomationBenchAdapter(BenchmarkAdapter):
    """AutomationBench 的统一接口实现。"""

    benchmark_id = "automationbench"
    label = "AutomationBench"
    capabilities = (
        "list", "describe", "preview", "compose", "materialize", "branches",
        "update", "delete", "acceptance", "run", "status",
    )
    #: 原生试次目录是 output/runs/<run_id>/native/<题号>__trial0/，里面有 result.json 与 agent/trajectory.json。
    #: core.traces 拼的查找模式是 '<位置模式>/<题号>*__*/agent/<文件名>'，所以这里只写文件名。
    trace_layout = (("runs/*/native",), "trajectory.json")

    def __init__(self, repo_root: Path):
        """保存项目根，并创建绑定到 benchmarks/automationbench 的服务。"""
        self.repo_root = Path(repo_root)
        self.service = AutomationBenchService(self.repo_root)

    def _tag(self, data: dict[str, Any]) -> dict[str, Any]:
        return {"benchmark": self.benchmark_id, **data}

    def list_tasks(self) -> list[dict[str, Any]]:
        """列出 30 道题：先 sales，再 marketing / operations / support / finance / hr，各域内按题号。"""
        rows = []
        for manifest in self.service.packages():
            rows.append(self._tag({
                "task_id": manifest["id"],
                "title": manifest.get("title") or manifest["id"],
                "description": manifest.get("description", ""),
                "domain": manifest.get("domain", ""),
                "source_id": manifest.get("source_id", ""),
                "layers": sorted({param["layer"] for param in manifest.get("parameters", [])}),
                "parameter_count": len(manifest.get("parameters", [])),
            }))
        return rows

    def describe(self, task_id: str) -> dict[str, Any]:
        """返回题包 manifest.json 并补上 benchmark 字段。"""
        return self._tag(self.service.describe(task_id))

    def compose(self, task_id: str, selection: dict[str, Any] | None = None, *, parent_branch_id: str | None = None) -> dict[str, Any]:
        """校验一组参数并给出四层归类、改动与可比性；不写磁盘。"""
        return self._tag(self.service.compose(task_id, selection, parent_branch_id=parent_branch_id))

    def preview(self, task_id: str, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """校验参数并返回 compose 结果加渲染后的题面正文。"""
        return self._tag(self.service.preview(task_id, selection))

    def materialize(self, task_id: str, selection: dict[str, Any] | None = None, name: str | None = None,
                    experiment: dict[str, Any] | None = None, parent_branch_id: str | None = None,
                    recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """在 benchmarks/automationbench/output/branches/ 下物化一个分支。"""
        return self._tag(self.service.materialize(task_id, selection, name, experiment, parent_branch_id, recipe=recipe))

    def list_branches(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出已有分支摘要，可按题号过滤。"""
        return [self._tag(item) for item in self.service.branches(task_id)]

    def update(self, branch_id: str, selection: dict[str, Any] | None = None, *, replace: bool = False,
               experiment: dict[str, Any] | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """从只读题包干净重建并原子替换分支。"""
        return self._tag(self.service.update(branch_id, selection, replace=replace, experiment=experiment, recipe=recipe))

    def delete(self, branch_id: str) -> dict[str, Any]:
        """删除分支目录。"""
        return self._tag(self.service.delete(branch_id))

    def acceptance(self, branch_id: str) -> dict[str, Any]:
        """运行分支结构校验与离线模拟世界探针，结果写进 acceptance.json。"""
        return self._tag(self.service.acceptance(branch_id))

    def run(self, branch_id: str, config: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交分支评测（config 支持 dry_run）；slot 不使用，并发由 Studio 槽位控制。"""
        return self._tag(self.service.run(branch_id, config, slot=slot))

    def status(self, run_id: str) -> dict[str, Any]:
        """读取 output/runs/<run_id>/run.json。"""
        return self._tag(self.service.get_run(run_id))

    def suites(self) -> list[dict[str, Any]]:
        """发布基线题集：每道已有 <题号>-base 分支的题配一个 control 分组。

        评测中心一次请求最多选 20 个分支（Evaluation.branches 的上限），30 道题按题号顺序每 20 题分成一份，
        每份 id 带首尾题号，例：AutomationBench-baseline-AB-01-AB-20 与 AutomationBench-baseline-AB-21-AB-30。
        基线分支尚未创建完时只列出已经存在的配对；一道都没有时返回空列表。
        """
        existing = {row["branch_id"] for row in self.service.branches()}
        pairs = []
        for manifest in self.service.packages():
            branch_id = f"{manifest['id']}-base"
            if branch_id in existing:
                pairs.append({"task": manifest["id"], "branch": branch_id, "group": "control"})
        if not pairs:
            return []
        suites = []
        for start in range(0, len(pairs), 20):
            chunk = pairs[start:start + 20]
            suites.append({
                "id": f"AutomationBench-baseline-{chunk[0]['task']}-{chunk[-1]['task']}",
                "benchmark": self.benchmark_id,
                "name": f"AutomationBench 基线（{chunk[0]['task']}–{chunk[-1]['task']}）",
                "pairs": chunk,
            })
        return suites

    def run_profiles(self) -> list[RunProfile]:
        """唯一运行声明：native 执行框架，模型沿用项目配置的求解模型，每题一次。"""
        settings, credential = self.service.profile()
        return [native_profile([credential], model=settings["WB_SOLVER_MODEL_ID"])]

    def _trial_dir(self, run_id: str, trial: str) -> tuple[Path, dict[str, Any]]:
        directory = core_runs.locate([self.service.runs], run_id)
        record = read_json(directory / "run.json")
        native = directory / "native"
        for path in sorted(native.glob("*/result.json")) if native.is_dir() else []:
            data = read_json(path)
            if data.get("task_name") != record.get("task_id"):
                continue
            if data.get("trial") == trial or path.parent.name.endswith(f"__{trial}") or path.parent.name.endswith("__trial0"):
                return path.parent, data
        raise ValueError("该试次的轨迹不存在")

    def trial_transcript(self, run_id: str, trial: str) -> list[dict[str, Any]]:
        """把一次原生试次读成句子序列（题面、模型思考与回复、工具调用与结果），给助手读全轨用。"""
        trial_dir, _ = self._trial_dir(run_id, trial)
        path = trial_dir / "agent" / "trajectory.json"
        if not path.is_file():
            raise ValueError("该试次的轨迹不存在")
        return traces.read_turns(path)

    def trial_artifacts(self, run_id: str, trial: str) -> dict[str, Any]:
        """返回一次试次的产物文件名与诊断信息。"""
        trial_dir, _ = self._trial_dir(run_id, trial)
        return {
            "files": [name for name in ("result.json", "agent/trajectory.json") if (trial_dir / name).is_file()],
            "dir": str(trial_dir),
            "issues": [],
        }
