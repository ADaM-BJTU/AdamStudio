"""SWE-bench Pro v2 的统一接口适配器：把协议规定的每个方法转给 SWEBenchProService，并声明这个评测的静态事实。

本模块不实现业务：清单、组合校验、分支 CRUD、验收和提交都在 service.py；这里做三件事——
- 用 _tag() 在返回的记录里补上 benchmark 字段；
- 声明 capabilities（实现了哪些接口）和 trace_layout（原生试次在 output/ 下的位置，供 core.traces 索引轨迹）；
- 覆写几个与轨迹有关的默认实现：历史试次要按题号和实例名两处找，分支题面直接读文件。

一次运行在磁盘上是（路径相对评测的 output/）：

    runs/run-<编号>/run.json                    状态、配置与试次评分
    runs/run-<编号>/generate/<试次名>/           模型解题的试次：result.json、agent/trajectory.json、agent/model.patch
    runs/run-<编号>/native/<试次名>/             官方 verifier 复评的试次：result.json、verifier/output.json

上游是 registry.EnvInterface（命令行与 Studio 后端都经它调用），下游是 service.py 与它的 results.py。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core.traces import choices, read_turns, summary, tool_names
from ...protocol import BenchmarkAdapter, InterfaceError
from ...spec.runs import RunProfile, native_profile
from . import results as native_results
from .service import SWEBenchProService, solver
from tools.records import identifier


class SWEBenchProAdapter(BenchmarkAdapter):
    """SWE-bench Pro v2 的统一接口实现（清单、组合校验、分支 CRUD、容器内验收与评测提交）。

    capabilities 列出的每个能力都对应下面一个方法，label 是评测中心显示的名字。
    这个评测的模型解题沿用项目配置里的执行器和模型（见 run_profiles），所以没有框架与模型清单，只有一个原生档位。
    """

    # 标识写成字面量：registry._sources() 只读源码，按这行字面量发现适配器并核对登记表。
    benchmark_id = "swe-bench-pro-v2"
    label = "SWE-bench Pro v2"
    capabilities = ("list", "describe", "preview", "compose", "materialize", "branches", "update", "delete",
                    "acceptance", "run", "status", "tools")
    # trace_layout 告诉 core.traces 原生试次在评测 output/ 下的位置，形状是 (位置模式列表, 轨迹文件名)。
    # Harbor 的试次目录是 <任务目录名前 32 个字符>__<随机后缀>，core.traces 再在位置模式下找 '<题号前 32 个字符>*__*/agent/trajectory.json'。
    # 分支的目录名是 <题号>-<名字>，所以各分支的试次目录都落在同一个查找模式里，再由 result.json 的 task_name 认题（分支沿用题号）。
    # 第一项是现行布局：经统一接口提交的运行把解题试次写在 runs/<run_id>/generate/ 下。
    # 第二项是统一入口直接跑出来的历史运行：作业目录是 output/<运行名>/generate/，里面是各道原题的解题试次。
    trace_layout = (("runs/*/generate", "*/generate"), "trajectory.json")

    def __init__(self, repo_root: Path):
        """保存项目根并绑定 SWEBenchProService。

        repo_root 供基类的 trials() 定位评测的 output/；题包、分支与运行目录由 service 按自己的位置推出。
        """
        self.repo_root = Path(repo_root)
        self.service = SWEBenchProService(self.repo_root)

    def _tag(self, data: dict[str, Any]) -> dict[str, Any]:
        """为单条返回记录统一补上 benchmark 字段。"""
        return {"benchmark": self.benchmark_id, **data}

    def list_tasks(self) -> list[dict[str, Any]]:
        """列出全部题包摘要（题号、标题、覆盖层与维度数）。

        每项形如 {'benchmark': 'swe-bench-pro-v2', 'task_id': 'qutebrowser-c09e143', 'title': '…', 'description': '…',
                  'layers': ['feedback', 'initial_state'], 'parameter_count': 3}。
        layers 是各维度所属的层去重后排序。
        """
        return [
            self._tag({
                "task_id": data["id"],
                "title": data.get("title") or data["id"],
                "description": data.get("description", ""),
                "layers": sorted({item["layer"] for item in data.get("parameters", [])}),
                "parameter_count": len(data.get("parameters", [])),
            })
            for data in self.service.packages()
        ]

    def describe(self, task_id: str) -> dict[str, Any]:
        """读取指定题目的完整 manifest.json，另加 benchmark；题号不合法或题目不存在时抛 ValueError / OSError。"""
        return self._tag(self.service.describe(task_id))

    def compose(self, task_id: str, selection: dict[str, Any] | None = None, *, parent_branch_id: str | None = None) -> dict[str, Any]:
        """校验参数组合并返回 `{params, layers, changes, comparability}`（不写磁盘），形状见 editor.compose.compose。

        参数值非法、或违反清单里的 requires / conflicts 时抛 ValueError。
        例：compose('qutebrowser-c09e143', {'discussion_hint': 'pop_and_template'}) 抛"组合冲突：discussion_hint='pop_and_template' 要求 instruction_detail 满足 'requirements_only'"。
        """
        return self._tag(self.service.compose(task_id, selection, parent_branch_id=parent_branch_id))

    def preview(self, task_id: str, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """校验参数并渲染最终题面正文：compose() 的全部键再加 instruction。"""
        return self._tag(self.service.preview(task_id, selection))

    def materialize(self, task_id: str, selection: dict[str, Any] | None = None, name: str | None = None, experiment: dict[str, Any] | None = None, parent_branch_id: str | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """创建新任务分支目录并写入 branch.json（未指定 name 时按参数值拼接）。

        未指定 name 时取 selection 各项值的字符串用 '-' 连接，selection 为空时取 'base'；分支号是 <题号>-<name>，同名分支已存在时抛 FileExistsError。
        按预设创建时 name 就是预设 id，例：分支 qutebrowser-c09e143-dehint。
        """
        name = name or "-".join(str(value) for value in (selection or {}).values()) or "base"
        return self._tag(self.service.materialize(task_id, selection, name, experiment, parent_branch_id, recipe=recipe))

    def list_branches(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出已生成的分支摘要（可按 task_id 过滤），每项带 accepted（验收通过是 True，未通过是 False，没验收过是 None）。"""
        return [self._tag(item) for item in self.service.branches(task_id)]

    def update(self, branch_id: str, selection: dict[str, Any] | None = None, *, replace: bool = False, experiment: dict[str, Any] | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """从只读原题干净重建并原子替换已有分支；replace 为 False 时把 selection 叠在分支原有参数上，为 True 时只用 selection。"""
        return self._tag(self.service.update(branch_id, selection, replace=replace, experiment=experiment, recipe=recipe))

    def delete(self, branch_id: str) -> dict[str, Any]:
        """安全删除指定分支目录；分支不存在时抛 FileNotFoundError。"""
        return self._tag(self.service.delete(branch_id))

    def acceptance(self, branch_id: str) -> dict[str, Any]:
        """在题目镜像的新容器里跑参考解、空补丁和各份补丁回放，把报告写进分支目录的 acceptance.json 并返回（带 benchmark 字段）。

        报告形如 {'branch_id': …, 'passed': True, 'method': 'harbor-container-scoring', 'verifier': 'contract',
                  'oracle': {'expected': 1, 'attempts': 5, 'rewards': […], 'pass^k': 1.0}, 'nop': {…}, 'patches': […],
                  'checks': [{'name': …, 'ok': True}, …], 'anomalies': [], 'checked_at': …}。
        run() 只接受 passed 为真的报告。
        """
        return self._tag(self.service.acceptance(branch_id))

    def run(self, branch_id: str, config: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交分支评测（config 只接受 dry_run），返回 run.json 的内容加 benchmark。

        干跑返回状态为 planned 的记录和将要执行的命令，不启动任何进程；正式提交返回状态为 queued 的记录，由后台 worker 执行。
        例：run('qutebrowser-c09e143-dehint', {'dry_run': True}) 返回的记录里 command 是
          ['bash', '<评测目录>/run.sh', '--generate', '<运行目录>/generate-config.json', '--config', '<运行目录>/native-config.json']。
        """
        return self._tag(self.service.run(branch_id, config))

    def status(self, run_id: str) -> dict[str, Any]:
        """读取 output/runs/<run_id>/run.json 并加上 benchmark 字段；记录不存在时抛 FileNotFoundError。"""
        return self._tag(self.service.get_run(run_id))

    def run_profiles(self) -> list[RunProfile]:
        """沿用评测自己的作业模板：执行器、模型和预算都取自项目配置，每道题只跑一次。

        返回 native_profile([<凭据的环境变量名>], model=<模型标识>)：harness 与模型都是 'native'，没有预算策略，run() 不接受额外参数。
        模型标识和凭据的变量名取自统一入口给当前执行器选定的模型通道（见 service.solver()）。
        例：默认执行器下模型的展示名是"沿用评测配置 · deepseek-v4.1-flash-workbuddy"。
        """
        model = solver()
        return [native_profile([model["api_key_env"]], model=model["model"])]

    def results(self, run_id: str) -> list[dict[str, Any]]:
        """一次运行的试次列表，只含可公开的字段（core.runs.PUBLIC_FIELDS）并附 passed。

        解题到达时限是一次失败的尝试，按未通过计：core.runs.passed() 因为试次带 error 返回 None，评测中心会把这样的运行记成评分不完整的异常，
        而时限是预算之内的结局。其余异常（模型侧报错、补丁在复评容器里没应用上）保持 None，由调用方当作异常处理。
        """
        rows = super().results(run_id)
        for row in rows:
            if row["error"] == "AgentTimeoutError":
                row["passed"] = False
        return rows

    def trials(self, task_id: str) -> list[dict[str, Any]]:
        """一道题的历史试次索引，按时间从新到旧。

        试次的 task_name 有两种写法，各找一遍再合并：
        - 经统一接口提交的运行跑的是分支，分支的 task.toml 沿用题号，task_name 的最后一段就是题号；
        - 统一入口直接跑的历史运行跑的是原题，task_name 是题库里的完整实例名，按清单 runtime.instance_id 给的实例名找。
        两边的编号都由"评测 + 相对路径 + 修改时间 + 大小"算出，不会重。
        索引只读解题试次，而得分写在同一次运行的复评试次里（native/ 下），所以每条的 reward 再按复评记录里的补丁路径去对应的那条复评上取。
        例：qutebrowser-c09e143 返回的记录里，前几条可能来自分支运行（branch 是分支号），后面是两轮历史运行留下的原题试次（branch 为 None，reward 是 1.0 与 0.0）。
        """
        rows = super().trials(task_id)
        seen = {row["id"] for row in rows}
        instance = self.service.instance_id(task_id)
        rows += [row for row in choices(self.repo_root, self.benchmark_id, instance, self.trace_layout) if row["id"] not in seen]
        return sorted(self._with_rewards(task_id, rows), key=lambda row: row["date"], reverse=True)

    def _with_rewards(self, task_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """给还没得分的试次记录补上 reward：轨迹在解题试次里，得分在复评试次里，按复评记录里的补丁路径去取（见 results.scored_reward）。"""
        for row in rows:
            if row.get("reward") is None:
                for trial_dir in self._trial_dirs(task_id, row["trial"]):
                    row["reward"] = native_results.scored_reward(trial_dir)[0]
                    break
        return rows

    def _trial_dirs(self, task_id: str, suffix: str):
        """按试次目录名的随机后缀找出解题试次的目录，只在 task_name 是这道题（题号或实例名）时产出。

        例：题号 flipt-e2bd19d、后缀 ZNx3ipX 时，命中 output/<运行名>/generate/instance_flipt-io__flipt-e2bd19d__ZNx3ipX。
        """
        root = (self.repo_root / "benchmarks" / self.benchmark_id / "output").resolve()
        names = {task_id, self.service.instance_id(task_id)}
        for layout in self.trace_layout[0]:
            for path in sorted(root.glob(f"{layout}/*__{suffix}/result.json")):
                result = native_results.read_native(path)
                if str(result.get("task_name") or "").split("/")[-1] in names:
                    yield path.parent

    def trial_summary(self, task_id: str, trace_id: str) -> dict[str, Any]:
        """一个历史试次的工具调用统计（call_count / tools / last_tools），reward 的取法同 trials()；查找范围也同。

        轨迹已被改写或删除时抛 ValueError("轨迹不存在或已更新…")。
        """
        try:
            row = summary(self.repo_root, self.benchmark_id, task_id, trace_id, self.trace_layout)
        except ValueError:
            row = summary(self.repo_root, self.benchmark_id, self.service.instance_id(task_id), trace_id, self.trace_layout)
        return self._with_rewards(task_id, [row])[0]

    def instructions(self, branch_id: str) -> dict[str, str]:
        """分支实际发布的题面（variant）和原题题面（original），在本进程直接读文件。

        两个文件都拒绝符号链接和越出各自根目录的路径（抛 InterfaceError('题面不可用')）：题面原文会经接口返回给调用方，不能让一个链接把别处的文件当作题面送出去。
        """
        task_id = identifier(self.service.get_branch(branch_id)["task_id"])
        original = self.service.source(task_id) / "instruction.md"
        variant = self.service.branches_dir / branch_id / "instruction.md"
        for path, root in ((original, self.service.source(task_id)), (variant, self.service.branches_dir)):
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise InterfaceError("题面不可用")
        return {"original": original.read_text(encoding="utf-8"), "variant": variant.read_text(encoding="utf-8")}

    def original_branch(self, task_id: str) -> str:
        """物化原题对照分支并返回 branch_id；Studio 批次里 kind 为 original 的题用它来运行。

        对照分支用空参数物化（题面、测试和参考解都与题库里的原题逐字相同），名字固定为 studio-original，所以 branch_id 是 '<题号>-studio-original'。
        """
        record = self.materialize(task_id, {}, name="studio-original", recipe={"native_original": True})
        return record["branch_id"]

    def run_root(self, run_id: str) -> Path:
        """一次运行的目录：记录、轨迹与产物都从这里读取，即 output/runs/<run_id>；run_id 不存在时抛 FileNotFoundError。"""
        from ...core.runs import locate

        return locate([self.service.runs], run_id)

    def trial_tools(self, run_id: str, trial: str) -> list[str]:
        """批次结果页用：一个解题试次按发生顺序调用过的工具名列表，只取名字。"""
        path = native_results.trajectory_path(self.run_root(run_id), trial)
        return [str(name)[:64] for name in tool_names(path) if name][:2000]

    def trial_transcript(self, run_id: str, trial: str) -> list[dict[str, Any]]:
        """一个解题试次的完整轨迹（句子序列），给助手读全轨用；读法见 core.traces 的 turns_of_steps。"""
        return read_turns(native_results.trajectory_path(self.run_root(run_id), trial))

    def trial_artifacts(self, run_id: str, trial: str) -> dict[str, Any]:
        """批次详情页用：一个解题试次的产物文件名与相对目录，不读取任何文件正文。"""
        names = native_results.artifact_names(self.run_root(run_id), trial)
        return {"files": names, "dir": f"generate/{identifier(trial)}/" if names else "", "issues": []}
