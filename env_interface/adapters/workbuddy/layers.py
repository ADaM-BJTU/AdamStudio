"""WorkBuddy 的四层装配：继承 env_interface/layers 的四个基类，改成"搭微数据集壳 + 跑题包 mutator"的做法。

父类的各层假设分支目录就是题目目录，直接在里面改 task.md、Dockerfile、opencode.json。
WorkBuddy 的原题是数据集里的一道题（datasets/wb-bench-<subset>-v1.0/tasks/<task_id>/，
  含 instruction.md、task.toml、environment/、tests/，code 分集另有 solution/），所以 initial_state 层先在分支目录里搭出一个只含这一道题的微数据集，
  再由各层调用题包 mutators.py 里的函数去改写。
service.WorkBuddyTask.generate() 的一次构建依次是：

    apply_layers(ctx)
      ├── WorkBuddyInitialStateLayer.apply   复制 dataset.toml、链接 shared/、复制原题；跑 initial_state 层的 mutator
      ├── WorkBuddyInteractionLayer.apply    跑 interaction 层的 mutator
      ├── WorkBuddyFeedbackLayer.apply       跑 feedback 层的 mutator；start-state 校验；防泄漏审计
      └── WorkBuddyAgentLayer.apply          跑 agent 层的 mutator；按需改 task.toml 的 [agent].timeout_sec

以分支 channel-period-compare-L4-017-rows_5000_skewed_commission 为例：产物在分支目录的 wb-bench-office-v1.0/tasks/ channel-period-compare-L4-017/ 下，
  相对原题变化的文件是 environment/workspace.tar.gz、tests/gold/gold_answer.json 和 tests/grading/eval_core.py，
  记在 branch_manifest.json 的 provenance.changed_files 里。

mutator 是题包 mutators.py 里的函数，
  约定签名是 (*, branch_task_dir, value, resolved_params, runtime_overrides)：直接改 branch_task_dir 下的文件，返回一个字典，
  记进 ctx.mutation_log。
维度归哪一层由 manifest 里维度的 layer 字段决定。
上游只有 service.py（WorkBuddyTask 持有四个层的实例，并构造 WorkBuddyLayerContext）；下游是 env_interface/layers 的基类，
  以及 benchmarks/workbuddy/src 里的原生函数（audit_isolation）。
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
from typing import Any, ClassVar

from pydantic import Field

from ...layers.agent import AgentLayer
from ...layers.base import LayerContext
from ...layers.feedback import FeedbackLayer
from ...layers.initial_state import InitialStateLayer
from ...layers.interaction import InteractionLayer
from ...spec.layers import AGENT, FEEDBACK, INITIAL_STATE, INTERACTION, LayerName
from .spec import WorkBuddyTaskSpec
from tools.records import write_text


class WorkBuddyLayerContext(LayerContext):
    """WorkBuddy 的分支构建上下文：在通用 LayerContext 之外，带上微数据集的路径、题包的 spec 与 mutator 模块，
      以及要写进 branch_manifest.json 的三份记录（runtime_overrides、mutation_log、start_state_checks）。

    与父类不同的两个路径属性：env_dir 是 <branch_task_dir>/environment（父类是 <分支目录>/environment）；workdir 读 manifest.runtime.workdir，
      缺省是 /workspace（父类缺省 /root）。
    例：office 题 channel-period-compare-L4-017 的分支里，
      branch_task_dir 是 <分支目录>/wb-bench-office-v1.0/tasks/channel-period-compare-L4-017。
    """

    subset: str = Field(..., description="所属 WorkBuddy 赛道：code | office | web。")
    dataset_root: Path = Field(..., description="上游只读数据集根目录（如 datasets/wb-bench-code-v1.0）。")
    branch_task_dir: Path = Field(..., description="分支微数据集内本题目录（<branch>/<dataset>/tasks/<task_id>）。")
    spec: WorkBuddyTaskSpec = Field(..., description="本题强类型 WorkBuddyTaskSpec。")
    mutators_mod: Any = Field(default=None, description="动态加载的 mutators.py 模块对象。")
    runtime_overrides: dict[str, Any] = Field(default_factory=dict, description="运行时覆盖（practice_feedback_mode / judge_mode / llm_judge_override）。")
    mutation_log: list[dict[str, Any]] = Field(default_factory=list, description="本次构建执行的 mutator 日志。")
    start_state_checks: list[dict[str, Any]] = Field(default_factory=list, description="verify_start_state 校验结果列表。")

    @property
    def env_dir(self) -> Path:
        """分支微数据集里本题的 environment/ 目录，即 ctx.branch_task_dir/environment。"""
        return self.branch_task_dir / "environment"

    @property
    def workdir(self) -> str:
        """容器内工作目录（WorkBuddy 缺省 '/workspace'）。"""
        return str(self.manifest.get("runtime", {}).get("workdir", "/workspace"))


def _run_layer_mutators(ctx: WorkBuddyLayerContext, layer_name: LayerName) -> None:
    """执行归属 layer_name 这一层的全部 mutator，并把每一条的执行记录追加到 ctx.mutation_log。

    只跑"取值不等于默认值"且声明了 mutator 的维度，按维度名的字典序执行，保证同样的参数每次以同样的顺序改文件。
    取值为默认值的维度什么都不做，所以原题基线（参数全是默认值）不执行任何 mutator。
    例：分支 channel-period-compare-L4-017-rows_5000_skewed_commission 只有 scale_and_weighted_rate_skew 不是默认值，
      它属于 initial_state 层，
      于是调用题包 mutators.py 里的 mutate_scale_and_weighted_rate_skew；它返回的字典记在 mutation_log 这一条的 details 里（如 {"settle_rows": 5204, "pay_rows": 5004, "channels": 20, ...}）。
    抛错：题包没有 mutator 模块抛 RuntimeError；模块里找不到函数抛 AttributeError。
    """
    dims = [
        dim
        for dim in ctx.spec.parameters
        if dim.layer == layer_name
        and ctx.params.get(dim.name) != dim.default
        and dim.mutator
    ]
    if not dims:
        return
    if ctx.mutators_mod is None:
        raise RuntimeError(f"任务 {ctx.task_id} 缺少 mutator 模块：{ctx.package_dir / ctx.spec.mutator_module}")

    for dim in sorted(dims, key=lambda d: d.name):
        # 只取冒号后面的函数名；冒号前面的模块名不用于定位，模块固定是 spec.mutator_module 指定的那个文件。
        fn_name = dim.mutator.split(":", 1)[-1]
        fn = getattr(ctx.mutators_mod, fn_name, None)
        if fn is None:
            raise AttributeError(
                f"未在 {ctx.package_dir / ctx.spec.mutator_module} 中找到 mutator 函数 {fn_name!r}"
            )
        meta = fn(
            branch_task_dir=ctx.branch_task_dir,
            value=ctx.params[dim.name],
            resolved_params=ctx.params,
            runtime_overrides=ctx.runtime_overrides,
        )
        ctx.mutation_log.append(
            {
                "parameter": dim.name,
                "layer": dim.layer,
                "old_value": dim.default,
                "new_value": ctx.params[dim.name],
                "grading_compatibility": dim.grading_compatibility or "A",
                "comparable_to_parent": dim.comparable_to_parent,
                "details": meta or {},
            }
        )


class WorkBuddyAgentLayer(AgentLayer):
    """WorkBuddy 的 agent 层：先跑声明在 agent 层的 mutator，再在题包声明了 agent_timeout_sec 维度时改写 task.toml 的时限，最后沿用父类的逻辑，
      按 agent_model / agent_permissions / opencode_config 写分支的 opencode.json。

    后三个键同样要先在题包 manifest 里声明成维度才会出现在 params 里，normalize() 会拒绝没有声明的参数。
    """

    layer_name: ClassVar[LayerName] = AGENT

    def set_timeout(self, task_toml_text: str, timeout_sec: float | int) -> str:
        """把 task.toml 文本里 [agent] 段的 timeout_sec 数值换成 timeout_sec 参数，返回新文本；找不到时抛 ValueError。

        正则从 [agent] 起匹配到下一个段之前，找第一个 "timeout_sec = <数字>"。
        前面不要求分隔符，所以键名以 timeout_sec 结尾的键（如 max_timeout_sec）也会被匹配到；上游数据集 200 道题的 [agent] 段都只有 timeout_sec 一个键。
        例：channel-period-compare-L4-017 的 task.toml 里是 "timeout_sec = 1800.0"，
          set_timeout(文本, 900) 之后这一行变成 "timeout_sec = 900.0"，其余行不变。
        """
        pattern = re.compile(r"(\[agent\][^\[]*?timeout_sec\s*=\s*)[0-9.]+", re.S)
        updated, count = pattern.subn(rf"\g<1>{float(timeout_sec)}", task_toml_text, count=1)
        if count == 0:
            raise ValueError("task.toml 中未找到 [agent] 段的 timeout_sec 字段")
        return updated

    def apply(self, ctx: LayerContext) -> None:
        """先跑 agent 层的 mutator；params 里有 agent_timeout_sec 且分支里有 task.toml 时改写时限；最后执行父类的 apply()。

        传入的不是 WorkBuddyLayerContext 时，只执行父类逻辑。
        """
        if isinstance(ctx, WorkBuddyLayerContext):
            _run_layer_mutators(ctx, AGENT)
            timeout_sec = ctx.params.get("agent_timeout_sec")
            task_toml = ctx.branch_task_dir / "task.toml"
            if timeout_sec is not None and task_toml.is_file():
                write_text(task_toml, self.set_timeout(task_toml.read_text(encoding="utf-8"), timeout_sec))
        super().apply(ctx)


class WorkBuddyInitialStateLayer(InitialStateLayer):
    """WorkBuddy 的 initial_state 层：搭出 Harbor 可以直接运行的微数据集，复制原题，再跑声明在 initial_state 层的 mutator。

    父类用 cp -al 硬链接复制整个原题目录并重写 task.md；这里换成 copy_task() 的三个步骤，题面保持 instruction.md。
    """

    layer_name: ClassVar[LayerName] = INITIAL_STATE

    def __init__(self, agent_layer: AgentLayer | None = None):
        super().__init__(agent_layer or WorkBuddyAgentLayer())

    def copy_task(self, ctx: LayerContext) -> None:
        """在分支目录 ctx.directory 下搭微数据集并复制原题，三步：

        1. 建 <分支目录>/<数据集目录名>/，把上游数据集的 dataset.toml 复制过来；
        2. 把上游的 shared/ 链接成同名符号链接（已经存在就不动）。
           shared/ 是各题共用的材料，这里只建链接，不复制；
        3. 把原题目录完整复制到 <分支目录>/<数据集目录名>/tasks/<题号>，也就是 ctx.branch_task_dir。
        例：分支 channel-period-compare-L4-017-rows_5000_skewed_commission 下有 wb-bench-office-v1.0/dataset.toml、wb-bench-office-v1.0/shared -> <上游数据集>/shared，
          以及 wb-bench-office-v1.0/tasks/channel-period-compare-L4-017/。
        原题目录不存在时抛 FileNotFoundError。
        """
        if not isinstance(ctx, WorkBuddyLayerContext):
            super().copy_task(ctx)
            return

        micro_root = ctx.directory / ctx.dataset_root.name
        micro_root.mkdir(parents=True, exist_ok=True)

        dataset_toml = ctx.dataset_root / "dataset.toml"
        if dataset_toml.is_file():
            shutil.copy2(dataset_toml, micro_root / "dataset.toml")

        shared_src = ctx.dataset_root / "shared"
        shared_dst = micro_root / "shared"
        if shared_src.is_dir() and not shared_dst.exists():
            os.symlink(shared_src.resolve(), shared_dst, target_is_directory=True)

        if not ctx.source.is_dir():
            raise FileNotFoundError(f"WorkBuddy 原题目录不存在：{ctx.source}")
        ctx.branch_task_dir.parent.mkdir(parents=True, exist_ok=True)
        # 完整复制，而不是父类的硬链接复制：mutator 会原地改写 instruction.md、workspace.tar.gz 等文件，硬链接会让改动写回只读的上游数据集。
        shutil.copytree(ctx.source, ctx.branch_task_dir, symlinks=True)

    def write_instruction(self, ctx: LayerContext) -> None:
        """只在 ctx.instruction 非空时，把它写进分支的 instruction.md。

        父类在这个步骤里渲染 task.md；WorkBuddy 的题面是 instruction.md，由原题复制而来、由 mutator 改写。
        WorkBuddyTask.context() 传入的 instruction 固定是空串，所以正常构建不会走到写入这一步。
        """
        if isinstance(ctx, WorkBuddyLayerContext) and ctx.instruction:
            write_text(ctx.branch_task_dir / "instruction.md", ctx.instruction)

    def prune_tests(self, ctx: LayerContext) -> None:
        """什么都不做。

        父类按 manifest.scoring.goals 改写 verifier/test.sh 来裁剪测试；WorkBuddy 的判分器在 tests/ 下，由题包的 mutator 负责，不走这套做法。
        """
        return

    def apply(self, ctx: LayerContext) -> None:
        """先搭微数据集并复制原题（copy_task），再跑声明在 initial_state 层的全部 mutator。

        不调用父类的 write_instruction / prune_tests，原因见这两个方法。
        """
        self.copy_task(ctx)
        if isinstance(ctx, WorkBuddyLayerContext):
            _run_layer_mutators(ctx, INITIAL_STATE)


class WorkBuddyInteractionLayer(InteractionLayer):
    """WorkBuddy 的 interaction 层：跑声明在 interaction 层的 mutator；题包自带 plugin.ts 时才沿用父类的 OpenCode 插件装配。

    interaction 层的 mutator 改的是智能体做题时要满足的契约和环境约束。
    例：feature-easy-add_python_dotenv_disabled 的 multi_entry_disabled_contract 维度属于 interaction 层，
      由 mutate_multi_entry_disabled_contract 改 instruction.md，并往 tests/ 里注入单测。
    """

    layer_name: ClassVar[LayerName] = INTERACTION

    def __init__(self, agent_layer: AgentLayer | None = None):
        super().__init__(agent_layer or WorkBuddyAgentLayer())

    def apply(self, ctx: LayerContext) -> None:
        """先跑 interaction 层的 mutator；仅当 params 里 environment_note 是 "misleading" 且题包目录里有 plugin.ts 时，
          才执行父类的 apply() 去装配误导插件。

        environment_note 同样要在题包 manifest 里声明成维度才会出现在 params 里，所以没有 plugin.ts 的题包不会走到父类。
        """
        if isinstance(ctx, WorkBuddyLayerContext):
            _run_layer_mutators(ctx, INTERACTION)
        if ctx.params.get("environment_note") == "misleading" and (ctx.package_dir / "plugin.ts").is_file():
            super().apply(ctx)


class WorkBuddyFeedbackLayer(FeedbackLayer):
    """WorkBuddy 的 feedback 层：跑声明在 feedback 层的 mutator，然后做两项强制检查——start-state 校验和防泄漏隔离审计。

    feedback 层的 mutator 改的是判分和反馈方式。
    例：board-material-update-timeline-excel 的 critical_consistency_weighted_grader 维度由 mutate_critical_consistency_weighted_grader 改 tests/grading/ 下的 eval_core.py，
      把评分换成核心 50% / 常规 50% 的加权聚合。
    """

    layer_name: ClassVar[LayerName] = FEEDBACK

    def __init__(self, interaction_layer: InteractionLayer | None = None):
        super().__init__(interaction_layer or WorkBuddyInteractionLayer())

    def apply(self, ctx: LayerContext) -> None:
        """依次：补齐 runtime_overrides 的两个缺省值（已经有就不动）→ 跑 feedback 层的 mutator → （可选）父类的障碍装配
        → start-state 校验 → 防泄漏隔离审计。最后两项任何一项不过都抛 RuntimeError，generate() 随之中断，这个分支不会被发布。

        传入的不是 WorkBuddyLayerContext 时只执行父类逻辑。
        """
        if not isinstance(ctx, WorkBuddyLayerContext):
            super().apply(ctx)
            return

        ctx.runtime_overrides.setdefault(
            "practice_feedback_mode", ctx.params.get("practice_feedback_mode", "none")
        )
        ctx.runtime_overrides.setdefault("judge_mode", ctx.params.get("judge_mode", "rule_only"))
        _run_layer_mutators(ctx, FEEDBACK)

        # 题包目录里有 notify.txt、且 feedback 档位不是 off 时，复用父类的容器外哨兵装配（规则脚本 rules.py + 字条 notify.txt）。
        mode = str(ctx.params.get("feedback", "off"))
        if mode != "off" and (ctx.package_dir / "notify.txt").is_file():
            super().apply(ctx)

        # 1. start-state 校验：题包的 mutators.py 可以提供 verify_start_state(branch_task_dir, resolved_params)，返回
           # [{"name", "passed", "detail"}, ...]，用来确认 mutator 改完之后分支确实处在预期的起点，例如
           # scale_5000_rows_present 确认输入表确实有 5000 多行。结果记进 ctx.start_state_checks，写进 branch_manifest.json；
           # 有一项不过就抛 RuntimeError。
        verify_start = getattr(ctx.mutators_mod, "verify_start_state", None) if ctx.mutators_mod is not None else None
        if callable(verify_start):
            checks = list(verify_start(ctx.branch_task_dir, ctx.params))
            ctx.start_state_checks.extend(checks)
            failed_start = [c for c in checks if not c.get("passed")]
            if failed_start:
                raise RuntimeError(f"Start-state verification failed for {ctx.directory.name}: {failed_start}")

        # 2. 防泄漏隔离审计：在分支的 instruction.md 和 environment/workspace.tar.gz（成员名和内容，xlsx 连单元格一起查）里查找禁用字符串，命中任何一处都抛 RuntimeError。
           # 禁用字符串 = 原生默认表 workspace_io.DEFAULT_FORBIDDEN_TOKENS（/tests/gold、gold_answer.json、eval_core.py 等）+ 题包的 spec.forbidden_leak_tokens。
           # 禁词表列的是困难分支必须移除的原题答案，原题基线（参数全是默认值）本身必然包含它们，所以基线不审计。
        from workbuddy_bench.env_harness.workspace_io import audit_isolation

        is_baseline = all(ctx.params.get(name) == default for name, default in ctx.spec.defaults.items())
        leak_violations = (
            []
            if is_baseline
            else audit_isolation(ctx.branch_task_dir, forbidden_tokens=ctx.spec.forbidden_leak_tokens)
        )
        if leak_violations:
            raise RuntimeError(f"Isolation audit failed for {ctx.directory.name}: {leak_violations}")
