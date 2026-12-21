"""用统一层接口装配 Harbor 分支：复制题目目录、写题面、登记两阶段提交的运行配置。

上游是题包的版本化预设 tasks._suite_v2.SuiteV2.generate()：它先构造 TerminalLayerContext，
  再依次调用 TerminalInitialStateLayer().apply() 和 TerminalInteractionLayer().apply()，
  最后把 ctx.runtime 写进分支记录的 facts.runtime。
下游是 runner._prepare_job()：它读 facts.runtime 决定上传哪些输入、执行哪条探测命令、收集哪些产物，以及是否启用两阶段提交。

两个层的分工：TerminalInitialStateLayer 复制 Harbor 题目目录的四样内容（environment/、tests/、task.toml）并写题面；TerminalInteractionLayer 在预设为 interaction 或 combined 时打开 v2_stage，
  并把两个提交阶段的交付物登记为产物，例如 {'source': '/app/.v2-submitted/1/input.tex', 'destination': 'stage-1-input.tex'}。
"""

import shutil
from pathlib import Path
from typing import Any

from pydantic import Field

from ...layers.base import EnvLayer, LayerContext


class TerminalLayerContext(LayerContext):
    """层之间共享的上下文，在公共字段之外加两项本评测专用的字段。

    公共字段有 source、directory、params、instruction 等。
    专用的两项是：outputs，分支要求交付的文件在容器内的路径；runtime，交给 runner 的运行配置，键有 inputs、probe、artifacts，交互分支还有 v2_stage。
    两项都由 SuiteV2.generate() 填好后再交给层。
    """

    outputs: list[str] = Field(default_factory=list)
    runtime: dict[str, Any] = Field(default_factory=dict)


class TerminalInitialStateLayer(EnvLayer):
    """initial_state 层：从原题目录搭出分支的底座，并写题面。

    不用公共的 InitialStateLayer，因为这里的分支不是在原题上做参数化改写，而是整份复制 Harbor 的题目目录。
    复制之后，公开输入和评分资料由 V2 版本化预设的生成器（tasks/_suite_v2.SuiteV2）写入。
    """

    layer_name = "initial_state"

    def apply(self, ctx):
        """把原题目录（ctx.source）的 environment/、tests/ 和 task.toml 复制到分支目录（ctx.directory），并写题面。

        复制的是 Harbor 题目目录的四样内容，之后 SuiteV2 按本题规则往 environment/ 与 tests/ 里生成公开输入和评分资料。
        """
        for name in ("environment", "tests"):
            shutil.copytree(ctx.source / name, ctx.directory / name)
        shutil.copyfile(ctx.source / "task.toml", ctx.directory / "task.toml")
        (ctx.directory / "instruction.md").write_text(ctx.instruction, encoding="utf-8")


class TerminalInteractionLayer(EnvLayer):
    """interaction 层：为 interaction、combined 两种预设登记两阶段提交的运行配置。

    只往 ctx.runtime 里写两项配置（v2_stage 开关和要搬运的产物清单），不写任何文件。
    """

    layer_name = "interaction"

    def apply(self, ctx):
        """预设为 interaction 或 combined 时登记两阶段提交：打开 v2_stage，并把每一阶段的交付物加进产物清单。

        两阶段提交指：智能体首次交付并通过后，题目在同一个会话里更新输入，要求再次交付。
        主机侧的 task_framework.v2_stage.StageExchange 校验每次提交并取回交付物，取回的位置是 /app/.v2-submitted/<阶段>/ <文件名>，
          所以这里为阶段 1、2 各登记一份产物，目标名是 stage-<阶段>-<文件名>。
        例：ctx.outputs 是
        ['/app/input.tex', '/app/v2-layout.log'] 时追加四项产物，其中有 {'source': '/app/.v2-submitted/1/input.tex',
        'destination': 'stage-1-input.tex'}。预设为 initial 时不做任何事。
        """
        profile = ctx.params.get("suite_v21") or ctx.params.get("suite_v2")
        if profile in ("interaction", "combined"):
            ctx.runtime["v2_stage"] = True
            names = [Path(path).name for path in ctx.outputs]
            ctx.runtime["artifacts"].extend(
                dict(source=f"/app/.v2-submitted/{stage}/{name}", destination=f"stage-{stage}-{name}")
                for stage in (1, 2) for name in names
            )
