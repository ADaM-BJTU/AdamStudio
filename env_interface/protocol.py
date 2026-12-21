"""统一环境接口的抽象协议：接入一个评测要实现哪些方法、这些方法返回什么。
本文件不认识任何评测。

上游是 registry.EnvInterface（按评测名把调用转给适配器）和 env_studio 后端（读适配器的声明）；下游是 adapters/ 下各评测的适配器。
评测接入之后，编辑器和评测中心不需要知道它是谁：它们只调用这里声明的方法。

适配器（adapter）：BenchmarkAdapter 的一个子类，一个实例对应一个评测。
它的成员分两类：
- 声明（类属性）：benchmark_id、label、capabilities、trace_layout，描述"这个评测是什么、能做什么"；
- 方法：list_tasks / describe / preview / compose / materialize / acceptance / run / status 等。
  标了 @abstractmethod 的必须实现；其余有默认实现，要么直接可用（如 results、trials），要么抛 InterfaceError("<benchmark_id> 尚未实现 …")。
  没有兜底：评测没有声明的能力就是没有。

以 Terminal-Bench 的适配器为例（adapters/terminal_bench/adapter.py）：

    benchmark_id = "terminal-bench-2.1"
    label = "Terminal-Bench 2.1"
    capabilities = ("list", "describe", "preview", "compose", "materialize", "branches", "update", "delete",
                    "acceptance", "run", "status", "check", "serve", "tools")

registry.list_benchmarks() 把这些声明报给评测中心；评测中心只把 run、status、branches、acceptance 四项都有的评测列为可运行。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    from .spec.runs import RunProfile


class InterfaceError(RuntimeError):
    """环境接口调用错误（参数非法、后端命令失败或能力未实现）。

    适配器用它表示"预期内的拒绝"，消息可以直接显示给用户。
    命令行（__main__.py）把它和 OSError、ValueError、KeyError 一起转成写到 stderr 的 JSON（{"error": <消息>}）和退出码 2。
    """


class BenchmarkAdapter(ABC):
    """单个评测后端需实现的统一环境接口。

    一个实例对应一个评测，构造时拿到项目根目录。
    方法分三组：
    - 只读查询：list_tasks、describe、load_spec、compose、preview、list_branches、status、results、trials 等；
    - 写分支：materialize、update、delete、acceptance；
    - 提交运行：run，以及声明可运行范围的 run_profiles。
    """

    #: 评测的唯一标识，也是它生成物目录的名字：<项目根>/benchmarks/<benchmark_id>/output/。
    benchmark_id: str
    #: 展示名，如 "Terminal-Bench 2.1"；留空时使用 benchmark_id（registry.list_benchmarks 写的是 adp.label or bid）。
    label: str = ""
    #: 能力（capabilities）：这个评测实现了哪些接口，取值是方法名，如 "run"、"serve"。
    #: 调用方据此判断能不能做某件事：评测中心只列出含 "run" 的评测，命令行的 check / serve 子命令先查这里再调用。
    capabilities: tuple[str, ...] = ()
    #: 轨迹布局（trace_layout）：(位置模式列表, 轨迹文件名)。
    #: 位置模式相对于 benchmarks/<评测>/output/，可含通配符；首项是现行布局，其余是封存的历史运行所在的目录。
    #: core.traces 用它找一道题的每一次试次。
    #: 例：Terminal-Bench 声明 (('runs/*/native', 'task-packages/runs/*/native', ...), 'trajectory.json')。
    #: None 表示该评测不提供轨迹索引：trials() 返回空列表，trial_summary() 抛 ValueError。
    trace_layout: tuple[tuple[str, ...], str] | None = None

    @abstractmethod
    def list_tasks(self) -> list[dict[str, Any]]:
        """返回该评测下所有任务包的摘要清单。

        三个内置评测的每一项都含 benchmark、task_id、title、description、layers（这道题涉及的层）和 parameter_count（可调维度数）。
        顺序由评测决定，registry.list_tasks() 不再排序。
        例：Terminal-Bench 的第一项是 {'benchmark': 'terminal-bench-2.1', 'task_id': 'cancel-async-tasks', 'title': '异步任务取消', 'description': ..., 'layers': ['feedback', 'initial_state', 'interaction'], 'parameter_count': 9}。
        """

    @abstractmethod
    def describe(self, task_id: str) -> dict[str, Any]:
        """返回指定题目的完整 TaskSpec 清单（manifest.json）。

        返回字典而不是 TaskSpec 对象；需要对象时用 load_spec。
        评测可以在这里附加字段，例如 Terminal-Bench 加上 native_run。
        题目不存在时抛什么由评测决定（Terminal-Bench 是读文件失败的 OSError）。
        """

    def load_spec(self, task_id: str) -> Any:
        """返回经 Pydantic 校验的 TaskSpec（或其评测子类），子类可覆写以保留评测扩展字段。

        默认实现把 describe() 的结果交给 TaskSpec.model_validate。
        评测有自己的清单子类时覆写它：Terminal-Bench 返回 TerminalBenchTaskSpec（维度上多一个 option_layers），WorkBuddy 返回 WorkBuddyTaskSpec。
        """
        from .spec.schema import TaskSpec

        return TaskSpec.model_validate(self.describe(task_id))

    def compose(self, task_id: str, selection: dict[str, Any] | None = None, *, parent_branch_id: str | None = None) -> dict[str, Any]:
        """校验参数组合、按四层归类并推导 changes 与可比性（不写磁盘）。

        返回 {task_id, params, layers, changes, comparability}，形状见 editor.compose.compose()。
        selection 是 "要改的维度 → 取值"，未给出的维度取原题默认值。
        parent_branch_id 给出时，changes 相对这个父分支的参数计算，否则相对原题的 defaults。
        参数不合法抛 ValueError。
        """
        raise InterfaceError(f"{self.benchmark_id} 尚未实现 compose")

    @abstractmethod
    def preview(self, task_id: str, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """校验参数并预览生效效果与最终题面（不写磁盘）。

        返回 compose() 的结果再加 instruction：按这组参数渲染出的题面正文，供界面在生成分支之前展示。
        """

    @abstractmethod
    def materialize(self, task_id: str, selection: dict[str, Any] | None = None, name: str | None = None, experiment: dict[str, Any] | None = None, parent_branch_id: str | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """生成完整任务分支并返回 branch.json 元数据。

        分支（branch）：在原题上按参数组合出来的变体，物化在 branches/<branch_id>/ 下。
        name 是分支名的后缀：
        给了就是 <task_id>-<name>；不给时由评测起名，core.branch_service 的默认实现生成 <task_id>-<UTC 时间>-<随机后缀>，
          如 constraints-scheduling-20261126T031916-06fff953。
        experiment 是实验分组标签，recipe 记录这个分支由哪次操作生成，parent_branch_id 指定对照的父分支。
        同名分支已存在时抛 FileExistsError。
        返回值即写入 branch.json 的字典，形状见 spec.schema.BranchRecord。
        """

    def list_branches(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出已生成的分支摘要（可按 task_id 过滤）。

        每项至少有 branch_id、task_id 和 params；默认实现在 core.branch_service.BranchService.branches，另带 changes、accepted（验收是否通过，
          未验收为 None）、created_at、path。
        """
        raise InterfaceError(f"{self.benchmark_id} 尚未实现 branches")

    def update(self, branch_id: str, selection: dict[str, Any] | None = None, *, replace: bool = False, experiment: dict[str, Any] | None = None, recipe: dict[str, Any] | None = None) -> dict[str, Any]:
        """从只读原题干净重建并替换指定分支。

        replace=False 时 selection 叠在分支现有参数之上（只改给出的维度）；replace=True 时以 selection 为全部参数，其余维度回到原题默认值。
        重建而不是原地修改，是为了不留下上一版的配置文件。
        """
        raise InterfaceError(f"{self.benchmark_id} 尚未实现 update")

    def delete(self, branch_id: str) -> dict[str, Any]:
        """安全删除指定分支目录。

        默认实现返回 {'branch_id', 'deleted': True, 'path'}；分支不存在抛 FileNotFoundError。
        """
        raise InterfaceError(f"{self.benchmark_id} 尚未实现 delete")

    @abstractmethod
    def acceptance(self, branch_id: str) -> dict[str, Any]:
        """对指定分支运行验收并返回验收报告。

        验收不经过模型：用参考产物或 Oracle 检查分支可用、评分规则可用。
        默认实现把报告写进分支目录的 acceptance.json，之后 list_branches() 里的 accepted 就取自它。
        """

    @abstractmethod
    def run(self, branch_id: str, config: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交分支评测并返回 run_id 与状态（支持 dry_run）。

        config 是评测自己的运行参数，原样来自调用方，各评测认的键不同：SkillsBench 只认 dry_run；
        Terminal-Bench 还认 harness、model、repeats 和预算（见它 run_profiles() 的 accepts）；WorkBuddy 还认 harness 和 base_trial。
        越界的键由评测报错。

        dry_run=True 表示只演不跑：照常校验参数、生成一条状态为 planned 的运行记录（里面列出本来要执行的命令），但不启动评测。
        正常运行返回的记录 status 是 queued，之后由后台进程改为 running、completed 或 error。

        slot 是并发槽位编号，取值 0 到 max_concurrency - 1；需要互斥的执行器据此选择锁。
        评测中心并发提交时每个后台进程占一个槽位，普通调用保持默认的 0。
        """

    @abstractmethod
    def status(self, run_id: str) -> dict[str, Any]:
        """查询运行状态与原生评分。

        返回评测 output/ 下这次运行的 run.json。
        记录里除了 create_run 写入的 run_id、branch_id、status、config、created_at、path，还有评测自己加的字段，
          例如 Terminal-Bench 的 results（每个原生试次的评分）和 summary。
        run_id 不存在时抛 FileNotFoundError。
        """

    def run_profiles(self) -> list[RunProfile]:
        """声明可用的执行框架及其模型、预算与凭据；未声明的评测不可运行。

        返回 spec.runs.RunProfile 的列表，顺序即评测中心的展示顺序，调用方留空不选时取第一项。
        评测沿用自己的作业模板时，用 spec.runs.native_profile() 生成唯一的一项。
        """
        raise InterfaceError(f"{self.benchmark_id} 尚未声明 run_profiles")

    def results(self, run_id: str) -> list[dict[str, Any]]:
        """按统一形状返回一次运行的试次，只含可公开的字段。

        默认实现把 status(run_id) 的记录交给 core.runs.trials()。
        每一项含 trial、reward、error、steps、tool_calls、input_tokens、output_tokens、started_at、finished_at、receipts、tests 和 passed；
        提示词、评分细节、命令输出、路径和凭据都不在其中。
        """
        from .core.runs import trials

        return trials(self.status(run_id))

    def suites(self) -> list[dict[str, Any]]:
        """评测发布的只读题集：至少含 id 和 pairs；pairs 的每一项是一道题的一个分支（task、branch）及其分组（group）。"""
        return []

    def guides(self) -> list[dict[str, Any]]:
        """评测为分支提供的说明条目，按展示顺序排列；至少含 branch、task、title。

        评测没有提供时返回空列表。
        """
        return []

    def instructions(self, branch_id: str) -> dict[str, str]:
        """分支实际发布的题面（variant）及其原题题面（original）。

        默认实现：在 list_branches() 里找到这个分支，取它的 task_id 和 params，再用空参数和分支参数各调一次 preview()，取各自的 instruction。
        分支不存在抛 InterfaceError。
        评测有现成的题面文件时覆写，Terminal-Bench 直接读分支目录里的 instruction.md。
        """
        row = next((item for item in self.list_branches() if item["branch_id"] == branch_id), None)
        if row is None:
            raise InterfaceError(f"分支不存在：{branch_id}")
        task_id = row["task_id"]
        return {"original": self.preview(task_id, {})["instruction"],
                "variant": self.preview(task_id, row["params"])["instruction"]}

    def snapshot(self, root: Path) -> BenchmarkAdapter:
        """返回绑定到冻结副本目录的适配器，副本里的分支不随之后的编辑变化。
        默认原地运行。

        冻结副本是评测中心为一个批次复制的分支目录（output/batches/<batch_id>/ 下）：批次运行期间有人 update 了正式分支，也不会改变这个批次跑的内容。
        root 是副本目录。
        默认实现返回 self，即不复制、直接用正式分支目录；Terminal-Bench 覆写为返回一个分支目录指向副本的适配器副本。
        """
        return self

    def freeze(self, branch_id: str) -> dict[str, Any]:
        """把正式分支复制进冻结副本并返回副本里的分支记录。
        默认原地运行，直接返回现有记录。

        只有在 snapshot() 之后这件事才可做。
        Terminal-Bench 的实现把 branches/<branch_id> 整个复制到副本目录，并把记录里的 path 改成副本里的路径。
        分支不存在抛 InterfaceError。
        """
        row = next((item for item in self.list_branches() if item["branch_id"] == branch_id), None)
        if row is None:
            raise InterfaceError(f"分支不存在：{branch_id}")
        return row

    def original_branch(self, task_id: str) -> str:
        """返回可按原生方式运行的原题分支编号。

        评测中心做"原题对照"时调用：它需要一个能像分支一样提交运行的原题。
        评测不支持时抛 InterfaceError（"<benchmark_id> 不支持原题对照"）；Terminal-Bench 的实现按 mode=original 物化名为 <task_id>-studio-original 的分支并返回它。
        """
        raise InterfaceError(f"{self.benchmark_id} 不支持原题对照")

    def trials(self, task_id: str) -> list[dict[str, Any]]:
        """任务的历史试次索引：id / date / branch / trial / reward。

        默认实现把 trace_layout 交给 core.traces.choices()，按时间从新到旧列出这道题的全部试次。
        trace_layout 为 None 的评测返回空列表。
        """
        if self.trace_layout is None:
            return []
        from .core.traces import choices

        return choices(self.repo_root, self.benchmark_id, task_id, self.trace_layout)

    def trial_summary(self, task_id: str, trace_id: str) -> dict[str, Any]:
        """一个历史试次的工具调用统计：call_count / tools / last_tools。

        默认实现转给 core.traces.summary()，在试次索引记录上追加统计。
        trace_layout 为 None 时抛 ValueError（"该评测不提供轨迹"）；trace_id 对应的轨迹已被改写或删除时同样抛 ValueError。
        """
        if self.trace_layout is None:
            raise ValueError("该评测不提供轨迹")
        from .core.traces import summary

        return summary(self.repo_root, self.benchmark_id, task_id, trace_id, self.trace_layout)

    def trial_tools(self, run_id: str, trial: str) -> list[str]:
        """一个试次轨迹里的工具名序列。

        基类不提供（抛 ValueError "该评测不提供轨迹"），需要的评测覆写。
        Terminal-Bench 返回该试次里按发生顺序排列的工具名；轨迹不存在或超过在线查看上限时抛 ValueError。
        """
        raise ValueError("该评测不提供轨迹")

    def trial_transcript(self, run_id: str, trial: str) -> list[dict[str, Any]]:
        """一个试次的完整轨迹，读成句子序列，给助手"读全轨"用（Studio 的 adam_get_trajectory 工具）。

        每句是 {"role", "text", "reasoning", "name", "arguments", "call_id"}：
        role 为 user 的是题目或用户说的话；assistant 是模型的一次思考（reasoning）、一段回复（text）或一次工具调用（name、arguments）；
        tool 是一次工具调用的结果（text），它的 call_id 和那次调用句上的是同一个值。字段含义见 core.traces 开头的说明。
        基类不提供（抛 ValueError "该评测不提供轨迹"），需要的评测覆写：把原生轨迹读成句子的函数在 core.traces（turns_of_steps、turns_of_events、turns_of_messages、read_turns）。
        """
        raise ValueError("该评测不提供轨迹")

    def trial_artifacts(self, run_id: str, trial: str) -> dict[str, Any]:
        """一个试次的产物文件名、相对目录和启动问题诊断；基类不提供，返回空字典。"""
        return {}
