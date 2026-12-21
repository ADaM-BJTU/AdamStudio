"""τ²-Bench BranchBench-20（tau2bench）的统一接口适配器：把 registry.EnvInterface 的请求转给 Tau2BenchService。

本评测的题面与场景来自 EditKit 1.0 的 τ²-Bench 部分（20 题，telecom 12 + retail 8），
  随包运行库是 sierra-research/tau2-bench 的提交 f8de30c（benchmarks/tau2bench/upstream）。
每个分支在磁盘上是 output/branches/<branch_id>/ 下的一组文件（instruction.md、prepared.json、branch.json、acceptance.json）；
运行时由评测自己的 worker 驱动被测 Agent 与用户模拟器（模型是 config.json 里两个角色在 envscaler/shared/llm.yaml 中的当前通道），

    output/runs/<run_id>/run.json                         状态、配置与试次评分
    output/runs/<run_id>/plan.json                        提交时冻结的 envkit.prepare 封套
    output/runs/<run_id>/native/results.json              原生试次与对话记录（simulations[]）
    output/runs/<run_id>/native/trials/<试次>/trial.json  效率指标采集用的试次指针
    output/runs/<run_id>/launch.log                       worker 与模型的输出

本类声明：
- capabilities：list / describe / preview / compose / materialize / branches / update / delete / acceptance / run / status / tools；
- trace_layout：原生结果文件在 output/ 下的位置（runs/*/native，轨迹文件名 results.json；索引由本类覆写的方法完成）；
- run_profiles()：τ-bench 2 原生运行器，模型是 config.json 的 agent_model 角色当前的通道，单题默认 900 秒；
- suites()：发布基线题集 BranchBench-20-baseline（每题配 <题号>-base 分支）。
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any

from ...core import runs as core_runs
from ...core import traces
from ...protocol import BenchmarkAdapter
from ...spec.runs import RunProfile
from tools.records import identifier, read_json
from . import results as native_results
from .service import Tau2BenchService, run_profile

#: 基线题集的标识；评测中心打开时默认选它。
BASELINE_SUITE = "BranchBench-20-baseline"


class Tau2BenchAdapter(BenchmarkAdapter):
    """τ-bench 2.0（BranchBench-20）的统一接口实现。"""

    benchmark_id = "tau2bench"
    label = "τ-bench 2.0"
    capabilities = (
        "list", "describe", "preview", "compose", "materialize", "branches",
        "update", "delete", "acceptance", "run", "status", "tools",
    )
    #: 原生结果文件是 output/runs/<run_id>/native/results.json；它与 core.traces 的目录型布局不同，
    #: 所以 trials() 与 trial_summary() 在本类覆写，这个声明只表示"本评测提供轨迹"。
    trace_layout = (("runs/*/native",), "results.json")

    def __init__(self, repo_root: Path):
        """保存项目根，并创建绑定到 benchmarks/tau2bench 的服务。"""
        self.repo_root = Path(repo_root)
        self.service = Tau2BenchService(self.repo_root)

    def _tag(self, data: dict[str, Any]) -> dict[str, Any]:
        return {"benchmark": self.benchmark_id, **data}

    def list_tasks(self) -> list[dict[str, Any]]:
        """列出 20 道题（TAU-A01…TAU-D05）：任务包清单里的题号、标题、摘要、领域与维度数。"""
        rows = []
        for manifest in self.service.packages():
            rows.append(self._tag({
                "task_id": manifest["id"],
                "title": manifest.get("title") or manifest["id"],
                "description": manifest.get("description", ""),
                "domain": manifest.get("domain", ""),
                "source_id": manifest.get("source_id", ""),
                "layers": sorted({p["layer"] for p in manifest.get("parameters", [])}),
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
        """在 benchmarks/tau2bench/output/branches/ 下物化一个分支。"""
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
        """提交分支评测（config 支持 harness、model、repeats、预算与 dry_run）；slot 不使用。"""
        return self._tag(self.service.run(branch_id, config, slot=slot))

    def status(self, run_id: str) -> dict[str, Any]:
        """读取 output/runs/<run_id>/run.json。"""
        return self._tag(self.service.get_run(run_id))

    def run_profiles(self) -> list[RunProfile]:
        """唯一运行声明：τ-bench 2 原生运行器，模型是 config.json 的 agent_model 角色当前的通道，单题默认 900 秒。"""
        return [run_profile()]

    def suites(self) -> list[dict[str, Any]]:
        """发布基线题集 BranchBench-20-baseline：每道已有 <题号>-base 分支的题配一个 control 分组。

        基线分支尚未全部创建时只列出已经存在的配对；一道都没有时返回空列表。
        例：20 道题都建好 <题号>-base 后返回 [{'id': 'BranchBench-20-baseline', ..., 'pairs': [{'task': 'TAU-A01', 'branch': 'TAU-A01-base', 'group': 'control'}, ...]}]。
        """
        existing = {row["branch_id"] for row in self.service.branches()}
        pairs = []
        for manifest in self.service.packages():
            branch_id = f"{manifest['id']}-base"
            if branch_id in existing:
                pairs.append({"task": manifest["id"], "branch": branch_id, "group": "control"})
        if not pairs:
            return []
        return [{
            "id": BASELINE_SUITE,
            "benchmark": self.benchmark_id,
            "name": "BranchBench-20 基线",
            "pairs": pairs,
        }]

    def _run_simulations(self, run_id: str) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
        """读一次运行的原生结果：返回 (运行目录, run.json, simulations)。"""
        directory = core_runs.locate([self.service.runs], run_id)
        record = read_json(directory / "run.json")
        path = native_results.results_path(directory / "native")
        if path is None:
            return directory, record, []
        return directory, record, native_results.simulations(path)

    def _find_simulation(self, run_id: str, trial: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
        """按试次标识（<题号>-trial-<序号> 或 trial<序号>）找回原生 simulation。"""
        directory, record, simulations = self._run_simulations(run_id)
        task_id = record.get("task_id", "")
        for index, sim in enumerate(simulations):
            number = sim.get("trial")
            number = index if number is None else int(number)
            if trial in (native_results.trial_name(task_id, number), f"trial{number}", sim.get("id")):
                return directory, record, sim
        raise ValueError("轨迹不存在或已更新，请重新选择当前环境包的试次。")

    def _trace_records(self, task_id: str) -> list[dict[str, Any]]:
        """按 output/runs/*/native/results.json 索引一道题的全部历史试次（新的在前）。"""
        root = self.service.runs
        records: list[dict[str, Any]] = []
        for path in sorted(root.glob("*/native/results.json")):
            directory = path.parents[1]
            run = read_json(directory / "run.json") if (directory / "run.json").is_file() else {}
            if run.get("task_id") not in (None, task_id):
                continue
            data = read_json(path)
            for index, sim in enumerate(data.get("simulations") or []):
                if not isinstance(sim, dict):
                    continue
                number = sim.get("trial")
                number = index if number is None else int(number)
                token = f"{self.benchmark_id}:{path}:{index}:{sim.get('id')}"
                records.append({
                    "id": sha256(token.encode()).hexdigest()[:24],
                    "date": sim.get("end_time") or sim.get("timestamp") or "",
                    "branch": run.get("branch_id"),
                    "trial": f"trial{number}",
                    "reward": native_results.reward_of(sim),
                    "_sim": sim,
                })
        records.sort(key=lambda row: row["date"], reverse=True)
        return records

    def trials(self, task_id: str) -> list[dict[str, Any]]:
        """一道题的历史试次索引：id / date / branch / trial / reward，新的在前。"""
        return [{key: row[key] for key in ("id", "date", "branch", "trial", "reward")}
                for row in self._trace_records(task_id)]

    def trial_summary(self, task_id: str, trace_id: str) -> dict[str, Any]:
        """一个历史试次的工具调用统计：在索引记录上追加 call_count / tools / last_tools。"""
        for row in self._trace_records(task_id):
            if row["id"] == trace_id:
                public = {key: row[key] for key in ("id", "date", "branch", "trial", "reward")}
                return {**public, **native_results.summary_of(row["_sim"])}
        raise ValueError("轨迹不存在或已更新，请重新选择当前环境包的试次。")

    def trial_tools(self, run_id: str, trial: str) -> list[str]:
        """一个试次按发生顺序调用过的工具名列表。"""
        _, _, sim = self._find_simulation(run_id, trial)
        return native_results.tool_names(sim)

    def trial_transcript(self, run_id: str, trial: str) -> list[dict[str, Any]]:
        """一个试次的完整轨迹，读成句子序列（题目、思考、回复、工具调用与结果）。"""
        _, _, sim = self._find_simulation(run_id, trial)
        return list(traces.turns_of_messages(sim.get("messages") or []))

    def trial_artifacts(self, run_id: str, trial: str) -> dict[str, Any]:
        """返回一次试次的产物文件名与目录。"""
        directory, _, sim = self._find_simulation(run_id, trial)
        native = directory / "native"
        return {
            "artifacts": ["results.json"],
            "artifact_dir": str(native) + "/",
        }
