"""SkillsBench v1.1 后端适配器：将统一环境接口请求委托给 SkillsBenchService 并附带 benchmark 标识。

本模块把 protocol.BenchmarkAdapter 规定的每个方法转给 SkillsBenchService，
  并用 _tag() 在返回的记录里补上 benchmark='skillsbench-v1.1'；另外声明这个评测的静态事实：capabilities（实现了哪些接口）、trace_layout（原生试次在 output/ 下的位置，
  供 core.traces 索引轨迹）和 run_profiles()（只能按评测自身的配置运行）。

上游是 registry.EnvInterface（CLI 与 Studio 后端都经它调用），下游是 service.py。
一次运行在磁盘上是（路径相对评测的 output/；原生输出在运行目录的 native/ 下）：

    runs/run-20261216T174011-3012d576/run.json                        状态与配置
    runs/<run_id>/native/<日期>__<时间>/<分支>__<随机后缀>/             BenchFlow 的作业目录与试次目录
        ├── result.json                                             评分：task_name、rewards.reward、error
        ├── verifier/ctrf.json                                      逐项测试汇总：results.summary
        └── agent/acp_trajectory.jsonl                              轨迹：每行一个事件，工具调用的 type 是 'tool_call'
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...protocol import BenchmarkAdapter
from ...spec.runs import RunProfile, native_profile
from .service import SkillsBenchService


class SkillsBenchAdapter(BenchmarkAdapter):
    """SkillsBench v1.1 的统一接口实现（清单、组合校验、分支 CRUD、Oracle 验收与评测提交）。

    capabilities 列出的每个能力都对应下面一个方法，label 是评测中心显示的名字。
    SkillsBench 的原生试次不由执行框架（OpenCode、Codex ACP 等）的声明驱动，而是由评测自己的 run_skillbench 脚本决定，所以这里没有框架与模型清单，只有一个原生档位。
    """

    benchmark_id = "skillsbench-v1.1"
    label = "SkillsBench v1.1"
    capabilities = ("list", "describe", "preview", "compose", "materialize", "branches", "update", "delete", "acceptance", "run", "status")
    # trace_layout 告诉 core.traces 原生试次在评测 output/ 下的位置，形状是 (位置模式列表, 轨迹文件名)。
    # 每个位置模式指向一个 BenchFlow 的作业目录，core.traces 再在它下面找 '<题号前 32 个字符>*__*/agent/acp_trajectory.jsonl'，也就是试次目录里的轨迹文件。
    # '????-??-??__*' 匹配的是作业目录名的形状：<YYYY-MM-DD>__<HH-MM-SS>，即日期、两个下划线、用短横线分隔的时间（每个 ? 恰好一个字符），
      # 例如 2026-12-03__21-40-45。
    # 第一项是现行布局 runs/<run_id>/native/<作业目录>。
    # 其余四项针对归档的运行：run_skillbench 不带 --jobs-dir 时把作业写到 output/<身份>/<日期>/<批次>/ 下（单题再加一层题号），调用方还会在下面继续分层，
      # 所以用 3 到 6 层 '*/' 覆盖这些深度。
    # 例如：
      # '*/*/*/????-??-??__*'      codex-smoke/2026-12-03/codex-two-more/2026-12-03__21-40-45
      # '*/*/*/*/????-??-??__*'    codex-smoke/2026-12-03/codex-smoke/dialogue-parser/2026-12-03__21-22-36
    # 更深的两层对应批次下再按分组、题目、尝试次数分目录的归档。
    trace_layout = (("runs/*/*/????-??-??__*", *("*/" * depth + "????-??-??__*" for depth in range(3, 7))),
                    "acp_trajectory.jsonl")

    def __init__(self, repo_root: Path):
        """初始化适配器并绑定 SkillsBenchService。

        service 用到的目录（benchmarks/skillsbench-v1.1 下的 task-packages/、skillsbench/ 和 output/）由 service.py 自身的位置推出，
          与 repo_root 无关。
        repo_root 供基类 BenchmarkAdapter 的 trials() 与 trial_summary() 定位评测的 output/，按 trace_layout 索引原生试次的轨迹。
        """
        self.repo_root = repo_root
        self.service = SkillsBenchService()

    def _tag(self, data: dict[str, Any]) -> dict[str, Any]:
        """为单条返回记录统一补上 benchmark 字段。"""
        return {"benchmark": self.benchmark_id, **data}

    def list_tasks(self) -> list[dict[str, Any]]:
        """列出全部任务包摘要（题号、标题、覆盖层与维度数）。

        每项形如 {'benchmark': 'skillsbench-v1.1', 'task_id': 'econ-detrending-correlation', 'title': '去趋势后的消费与投资相关性', 'description': '…', 'layers': ['feedback', 'initial_state', 'interaction'], 'parameter_count': 4}。
        layers 是各维度所属的层去重后排序，description 取清单里的摘要，没有时是空串。
        """
        return [
            self._tag({
                "task_id": d["id"],
                "title": d.get("title", d["id"]),
                "description": d.get("description", ""),
                "layers": sorted({p["layer"] for p in d.get("parameters", [])}),
                "parameter_count": len(d.get("parameters", [])),
            })
            for d in self.service.packages()
        ]

    def describe(self, task_id: str) -> dict[str, Any]:
        """读取指定题目的完整 manifest.json。

        返回的是题包里 manifest.json 的原始字典，另加 benchmark。
        例：describe('econ-detrending-correlation') 的键是 benchmark、id、version、title、difficulty、category、description、defaults、parameters、presets、constraints、scoring、runtime。
        题号不合法或不存在的题目由 service 抛出 ValueError / OSError。
        """
        return self._tag(self.service.describe(task_id))

    def compose(self, task_id: str, selection: dict[str, Any] | None = None, *, parent_branch_id: str | None = None) -> dict[str, Any]:
        """校验参数组合并返回 `{params, layers, changes, comparability}`（不写磁盘）。

        params 是补齐默认值后的完整参数，layers 按四层归类，changes 是相对基线（原题或 parent_branch_id 指定的对照分支）改动的维度，comparability 说明改动后评分是否仍同口径。
        参数值非法、或违反清单里的 requires / conflicts 时抛 ValueError，例如 input_revision=once 要求 feedback 满足 'disturb*'。
        例：compose('econ-detrending-correlation', {'skill': 'removed', 'feedback': 'disturb-final-3'}) 的 layers 是 {'initial_state': {'skill': 'removed'}, 'interaction': {'environment_note': 'off', 'input_revision': 'off'}, 'feedback': {'feedback': 'disturb-final-3'}, 'agent': {}}。
        """
        return self._tag(self.service.compose(task_id, selection, parent_branch_id=parent_branch_id))

    def preview(self, task_id: str, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """校验参数并渲染最终题面正文 `instruction`（不写磁盘）。

        返回 compose() 的全部键再加 instruction。
        例：preview('econ-detrending-correlation', {'skill': 'removed'}) 的 instruction 以 '\nIn macroeconomics' 开头，
          与分支 task.md 里 YAML 头之后的那段正文一致。
        """
        return self._tag(self.service.preview(task_id, selection))

    def materialize(self, task_id: str, selection: dict[str, Any] | None = None, name: str | None = None, experiment: dict[str, Any] | None = None, parent_branch_id: str | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """创建新任务分支目录并写入 branch.json（未指定 name 时按参数值拼接）。

        未指定 name 时取 selection 各项值的字符串用 '-' 连接（只含显式给出的覆盖值），selection 为空时取 'base'；分支号是 <题号>-<name>，
          同名分支已存在时抛 FileExistsError。
        返回的是 branch.json 的内容加 benchmark。
        例：materialize('econ-detrending-correlation', {'skill': 'removed', 'feedback': 'disturb-final-3'}) 不给 name 时分支号是 econ-detrending-correlation-removed-disturb-final-3。
        """
        name = name or "-".join(str(v) for v in (selection or {}).values()) or "base"
        return self._tag(self.service.materialize(task_id, selection, name, experiment, parent_branch_id, recipe=recipe))

    def list_branches(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出已生成的任务分支摘要（可按 task_id 过滤）。

        每项形如 {'benchmark': 'skillsbench-v1.1', 'branch_id': 'econ-detrending-correlation-hard-final', 'task_id': 'econ-detrending-correlation', 'params': {…}, 'changes': {…}, 'accepted': True, 'created_at': '2026-12-05T13:19:34.682946+00:00', 'path': '…'}。
        accepted 取自分支目录的 acceptance.json：验收通过是 True，未通过是 False，还没验收过是 None。
        """
        return [self._tag(item) for item in self.service.branches(task_id)]

    def update(self, branch_id: str, selection: dict[str, Any] | None = None, *, replace: bool = False, experiment: dict[str, Any] | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """从上游原题干净重建并原子替换已有分支（杜绝旧配置累积残留）。

        replace 为 False 时把 selection 叠在分支原有的 params 上，为 True 时只用 selection。
        构建在临时目录里完成，旧分支目录先挪开、新目录改名到位，中途失败不会留下改了一半的分支。
        """
        return self._tag(self.service.update(branch_id, selection, replace=replace, experiment=experiment, recipe=recipe))

    def delete(self, branch_id: str) -> dict[str, Any]:
        """安全删除指定分支目录。

        branch_id 先经 identifier 校验（只认字母、数字、下划线、点和短横线），拼出的路径不会越出 branches/。
        分支不存在时抛 FileNotFoundError。
        """
        return self._tag(self.service.delete(branch_id))

    def acceptance(self, branch_id: str) -> dict[str, Any]:
        """执行 BenchFlow Oracle 验收并保存 acceptance.json。

        让参考解（分支里的 oracle/）在分支上完整跑一遍，确认改造后的分支仍然可解、判分仍然给满分。
        返回的报告同时写进分支目录的 acceptance.json，
          形如 {'method': 'benchflow-oracle', 'passed': True, 'exit_code': 0, 'reward': 1.0, 'error': None, 'tests': {'passed': 4, 'failed': 0, 'tests': 4}, …}。
        """
        return self._tag(self.service.acceptance(branch_id))

    def run(self, branch_id: str, config: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """通过 run_skillbench 提交评测（config 支持 `dry_run: true`）。

        config 只接受 dry_run 一个键，详见 SkillsBenchService.run。
        干跑返回状态为 planned 的记录和将要执行的命令，不启动任何进程；正式提交返回状态为 queued 的记录，由后台 worker 执行。
        slot 是并发槽位编号，这里不使用：并发由 run_skillbench 自己的参数决定。
        例：run('xlsx-recover-data-original', {'dry_run': True}) 返回的记录是
        {'benchmark': 'skillsbench-v1.1', 'run_id': 'run-20261216T174011-3012d576',
         'branch_id': 'xlsx-recover-data-original', 'status': 'planned', 'config': {'dry_run': True},
         'command': ['bash', '<项目根>/benchmarks/skillsbench-v1.1/run_skillbench', 'env-interface',
                     'xlsx-recover-data-original', '…/output/runs/run-20261216T174011-3012d576/native'], …}
        """
        return self._tag(self.service.run(branch_id, config))

    def status(self, run_id: str) -> dict[str, Any]:
        """按 run_id 查询运行状态与原生评分。

        返回 output/runs/<run_id>/run.json 的内容加 benchmark。
        status 依次是 queued（已提交）、running（worker 在跑）、completed 或 error；干跑的记录停在 planned。
        结束后的记录带上 reward、error 和 tests。
        记录不存在时抛 FileNotFoundError。
        """
        return self._tag(self.service.get_run(run_id))

    def run_profiles(self) -> list[RunProfile]:
        """由 run_skillbench 按评测自身配置选择模型，每题运行一次。

        返回 native_profile(['CLI_PROXY_API_KEY'])，即"沿用评测自己的作业模板"：harness 与模型都是 'native'，没有预算策略（budget 为 None），
          run() 不接受额外参数（accepts 为空），重复次数固定为 1，启动前必须存在的环境变量只有 CLI_PROXY_API_KEY。
        用哪个 Agent（AGENT_TYPE）、哪个模型（MODEL_NAME）由 run_skillbench 按环境变量和自己的缺省值决定，评测中心只需要在计划里带上凭据名。
        例：评测中心为 skillsbench-v1.1 出的计划里 config 是 {'harness': 'native', 'model': 'native', 'repeats': 1}，
          标签是"原生执行框架"和"沿用评测配置"。
        """
        return [native_profile(["CLI_PROXY_API_KEY"])]
