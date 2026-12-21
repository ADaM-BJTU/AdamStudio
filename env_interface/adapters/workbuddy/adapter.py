"""WorkBuddy 的统一接口适配器：把 registry.EnvInterface 发来的请求转交给 WorkBuddyService，并声明这个评测的能力和原生试次的位置。

registry.BUILTIN 按 "workbuddy.WorkBuddyAdapter" 登记本类，EnvInterface 启动时实例化它并持有唯一的一个实例；评测中心后端只经过 registry.api 调用，
  不直接导入本模块。
本类自己几乎不含逻辑：方法先归一化参数，再调 self.service（WorkBuddyService）的同名方法，最后用 _tag() 给返回值补上 benchmark="workbuddy"。
分支构建、验收和提交运行的实现都在 service.py。
本类对外声明的三样东西：
- capabilities：实现了哪些接口方法。
  CLI 的 check / serve 子命令据它拒绝不支持的评测，评测中心据 capabilities 是否包含提交运行所需的四项来判断这个评测能不能提交运行；
- trace_layout：原生试次轨迹在 output/ 下的位置，供 core.traces 建立历史试次索引；
- run_profiles()：这个评测能怎样运行，这里只有"沿用评测自己的作业模板"一种。
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ...core.solver import project_solver
from ...protocol import BenchmarkAdapter
from ...spec.runs import RunProfile, native_profile
from .service import WorkBuddyService
from .spec import WorkBuddyTaskSpec


class WorkBuddyAdapter(BenchmarkAdapter):
    """WorkBuddy 的统一接口实现。

    除 profile() 和 run_profiles() 之外，每个方法都是对 WorkBuddyService 的一层转发，细节见 service.py。
    """

    benchmark_id = "workbuddy"
    label = "WorkBuddy"
    capabilities = (
        "list",
        "describe",
        "preview",
        "compose",
        "materialize",
        "branches",
        "update",
        "delete",
        "acceptance",
        "run",
        "status",
    )
    # 原生试次（trial）的轨迹在 output/ 下的位置模式和轨迹文件名。
    # core.traces 用它拼出查找模式 "{位置模式}/<题目 ID 前 32 个字符>*__*/agent/trajectory.json"。
    # 两个位置模式对应 Harbor 作业目录的两种放法：
      # "*/native/*"     output/office/native/2026-11-21__17-25-59/channel-period-compare-L4-017__LbFikBe/
      # "*/*/native/*"   output/env_interface/run-20261215T145957-c68b35ec/native/2026-12-15__23-00-03/
                           # sdk-status-compatibility-matrix__jKXGFwL/
    # 前者是按分集直接跑的作业目录（office、web 等）；后者是统一接口提交的运行目录（output/runs/ 下的新运行形状相同）和按批次建的作业目录。
    # 每一级 "*" 只匹配一层目录。
    trace_layout = (("*/native/*", "*/*/native/*"), "trajectory.json")

    def __init__(self, repo_root: Path):
        """保存项目根目录，并创建绑定到 <项目根>/benchmarks/workbuddy 的 WorkBuddyService。"""
        self.repo_root = Path(repo_root)
        self.service = WorkBuddyService(self.repo_root / "benchmarks" / "workbuddy")

    def _tag(self, data: dict[str, Any]) -> dict[str, Any]:
        """给一条返回记录补上 benchmark 字段，值固定是 "workbuddy"，让上层不用靠上下文就知道它属于哪个评测。"""
        return {"benchmark": self.benchmark_id, **data}

    def list_tasks(self) -> list[dict[str, Any]]:
        """列出全部题包的摘要，每条含 benchmark、task_id、subset、title、description、layers、parameter_count；
        layers 是各维度所属的四层名，去重排序。

        例：channel-period-compare-L4-017 这一条是
        {"benchmark": "workbuddy", "task_id": "channel-period-compare-L4-017", "subset": "office",
        "title": "渠道结算与回款多指标环比同比分析", "layers": ["initial_state"], "parameter_count": 3}。
        数据来自 task-packages/tasks/*/manifest.json，按题号排序。
        """
        return [
            self._tag({
                "task_id": d["id"],
                "subset": d.get("subset", ""),
                "title": d.get("title", d["id"]),
                "description": d.get("description", ""),
                "layers": sorted({p["layer"] for p in d.get("parameters", [])}),
                "parameter_count": len(d.get("parameters", [])),
            })
            for d in self.service.packages()
        ]

    def describe(self, task_id: str) -> dict[str, Any]:
        """返回题目 manifest.json 的原始字典并补上 benchmark 字段；task_id 可带分集前缀。"""
        return self._tag(self.service.describe(task_id))

    def load_spec(self, task_id: str) -> WorkBuddyTaskSpec:
        """返回经 WorkBuddyTaskSpec 校验的强类型清单，保留 WorkBuddy 的扩展字段（subset、mutator、linked_mutations 等）。"""
        return self.service.load_spec(task_id)

    def compose(
        self,
        task_id: str,
        selection: dict[str, Any] | None = None,
        *,
        parent_branch_id: str | None = None,
    ) -> dict[str, Any]:
        """校验一组参数并返回补全后的视图，不写磁盘；task_id 可带分集前缀。

        例：compose("channel-period-compare-L4-017", {"scale_and_weighted_rate_skew": "rows_5000_skewed_commission"}) 返回
        {"benchmark": "workbuddy", "task_id": ..., "params": {...补齐默认值后的全部参数...},
        "layers": {...按四层归类...},
        "changes": {"scale_and_weighted_rate_skew":
        {"before": "default", "after": "rows_5000_skewed_commission", "layer": "initial_state"}},
        "comparability": {"comparable_to_parent": false, "breaking_dims": [...],
        "grading_compatibility": "C"},
        "subset": "office", "linked_mutations": {...}, "value_descriptions": {...}}。
        参数非法，或违反题包声明的 requires / conflicts 时抛 ValueError。给 parent_branch_id 时以那个分支的参数为基线。
        """
        return self._tag(self.service.compose(task_id, selection, parent_branch_id=parent_branch_id))

    def preview(self, task_id: str, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """校验参数并渲染最终题面的正文 instruction，连同 compose() 的那套字段一起返回，不写磁盘。

        例：上面那组参数的 instruction 是 221 个字符的题面正文；参数全为默认值时就是原题 instruction.md 的内容。
        """
        return self._tag(self.service.preview(task_id, selection))

    def materialize(
        self,
        task_id: str,
        selection: dict[str, Any] | None = None,
        name: str | None = None,
        experiment: dict[str, Any] | None = None,
        parent_branch_id: str | None = None,
        recipe: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """生成一个分支并返回 branch.json 的记录（补上 benchmark 字段）；分支目录里同时有 branch_manifest.json。

        分支目录名是 <题号>-<名字>。
        name 没给时由这次改动的取值拼成：只取与默认值不同的维度取值，用 "-" 连接；没有改动时叫 base。
        例：题号 channel-period-compare-L4-017、scale_and_weighted_rate_skew 设为 rows_5000_skewed_commission，
          分支目录是 task-packages/branches/channel-period-compare-L4-017-rows_5000_skewed_commission/。
        """
        tid = self.service.normalize_task_id(task_id)
        if not name:
            spec = self.service.load_spec(tid)
            changed_vals = [
                str(v)
                for k, v in (selection or {}).items()
                if k in spec.defaults and v != spec.defaults[k]
            ]
            name = "-".join(changed_vals) or "base"
            # 题号本身就可能很长；题号加名字超过 110 个字符时截短名字并接 8 位哈希，保持可读又不与其他分支重名。
            if len(tid) + 1 + len(name) > 110:
                digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
                keep = max(8, 100 - len(tid))
                name = f"{name[:keep].rstrip('-_.')}-{digest}"
        return self._tag(
            self.service.materialize(
                tid,
                selection,
                name,
                experiment,
                parent_branch_id,
                recipe=recipe,
            )
        )

    def list_branches(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出现有分支的摘要；每条含 branch_id、task_id、params、changes、accepted、created_at、path 和 benchmark 字段。
        accepted 是最近一次验收是否通过，没验收过是 None。
        给 task_id 时只列这道题的。

        例：list_branches("channel-period-compare-L4-017") 返回三个分支，其中一条是
        {"benchmark": "workbuddy",
        "branch_id": "channel-period-compare-L4-017-unaligned_channels_and_messy_dirty",
        "task_id": "channel-period-compare-L4-017", "params": {...}, "changes": {...}, "accepted": true, ...}。
        只有带 branch.json 的分支目录会被列出。
        """
        tid = self.service.normalize_task_id(task_id) if task_id else None
        return [self._tag(item) for item in self.service.branches(tid)]

    def update(
        self,
        branch_id: str,
        selection: dict[str, Any] | None = None,
        *,
        replace: bool = False,
        experiment: dict[str, Any] | None = None,
        recipe: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """从上游原题干净重建一个已有分支，并原子替换它的目录；返回新的 branch.json 记录。

        replace=True 时用 selection 完全替换分支已有的参数，否则在已有参数上叠加；experiment、recipe 不给时沿用分支已有的值。
        重建之后分支的 content_id 可能改变，早先基于它的运行记录会被 get_run() 标成不是当前版本。
        """
        return self._tag(
            self.service.update(
                branch_id,
                selection,
                replace=replace,
                experiment=experiment,
                recipe=recipe,
            )
        )

    def delete(self, branch_id: str) -> dict[str, Any]:
        """删除分支目录；branch_id 不是合法标识时抛 ValueError，目录不存在时抛 FileNotFoundError。"""
        return self._tag(self.service.delete(branch_id))

    def acceptance(self, branch_id: str) -> dict[str, Any]:
        """对分支跑验收（实现在 WorkBuddyTask.acceptance），报告写进分支目录的 acceptance.json 并返回。"""
        return self._tag(self.service.acceptance(branch_id))

    def run(self, branch_id: str, config: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交分支评测并返回运行记录；config 接受 harness、dry_run、base_trial 三个键，含义见 WorkBuddyService.run。

        slot 是统一接口的并发槽位编号，WorkBuddy 不使用它：同一分集的互斥由原生启动器的分集锁保证，见 WorkBuddyService.run 的说明。
        """
        return self._tag(self.service.run(branch_id, config))

    def status(self, run_id: str) -> dict[str, Any]:
        """返回运行记录 run.json 的内容，补上 benchmark 字段和 current_version 标注，见 WorkBuddyService.get_run。"""
        return self._tag(self.service.get_run(run_id))

    def profile(self) -> tuple[dict[str, Any], str]:
        """返回项目配置里的 WorkBuddy 求解模型参数，以及保存其凭据的环境变量名（WB_SOLVER_API_KEY）。

        读的是 envscaler/shared/llm.yaml 的 workbuddy_solver 一节。
        返回的第一项是参数字典，其中有模型号 WB_SOLVER_MODEL_ID（现为 deepseek-v4.1-flash-workbuddy）等；这里只给出环境变量名，不读凭据本身。
        """
        return project_solver(self.repo_root)

    def run_profiles(self) -> list[RunProfile]:
        """声明这个评测能怎样运行：只有一种，harness 是 "native"，即沿用 WorkBuddy 自己的作业模板，模型取项目配置的求解模型，每道题只跑一次（max_repeats=1）。

        返回的 RunProfile 里 models 只有一项，id 是 "native"，label 是 "沿用评测配置 · <模型号>"；credentials 是
        ["WB_SOLVER_API_KEY"]，表示启动前这个环境变量必须存在。没有在这里声明的执行框架和模型，统一接口一律拒绝。
        """
        settings, key = self.profile()
        return [native_profile([key], model=settings["WB_SOLVER_MODEL_ID"])]
