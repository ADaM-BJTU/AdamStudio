"""initial_state 层：复制原题、写入题面与时限、按终点裁剪测试、移除技能与改写 JSON。

initial_state 决定模型一开始看到什么：输入数据、题面、带着哪些技能、验收查到哪一步。
InitialStateLayer 是给各评测继承的默认实现，上游是 SkillsBenchTask.prepare（以及 WorkBuddy 的子类），
  下游写分支目录里的 task.md 与 verifier/test.sh。
BenchFlow 的 task.md 分两段：开头是两条 '---' 之间的 YAML 头（版本、难度、verifier / agent / environment 的时限与资源），之后是给模型看的正文。
以 skillsbench/tasks/dialogue-parser/task.md 为例：

    ---
    schema_version: '1.3'
    metadata:
      difficulty: ...
    verifier:
      timeout_sec: 900.0
    agent:
      timeout_sec: 900.0
    environment:
      build_timeout_sec: 600.0
    ---

    You will implement a dialogue parser ...

split_task_md() 在第二条分隔线处把它拆成头和正文。
分支的 task.md 用原题的头加新的正文重新拼出，agent.timeout_sec 按 agent_timeout_sec 改写；verifier 与 environment 的时限不动。
"""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
import shutil
import subprocess
from typing import ClassVar

from ..spec.layers import INITIAL_STATE, LayerName
from .agent import AgentLayer
from .base import EnvLayer, LayerContext
from tools.records import read_json, write_json, write_text


def split_task_md(text: str) -> tuple[str, str]:
    """把 BenchFlow task.md 拆成 YAML 头（含分隔线）和题面正文。

    返回 (head, body)：head 以 '---\\n' 开头、以 '---\\n' 结尾，两条分隔线都留在 head 里；body 是第二条分隔线之后的内容，开头的换行原样保留。
    例：对 skillsbench/tasks/dialogue-parser/task.md，head 共 43 行，
      末尾是 '  gpus: 0\\n---\\n'；body 以 '\\nYou will implement a dialogue' 开头。

    文件里凑不够两条 '---\\n' 分隔线时抛 ValueError（解包失败）：那不是 BenchFlow 的题面格式。
    """
    _, head, body = text.split("---\n", 2)
    return "---\n" + head + "---\n", body


def patch_json(path: Path, **changes) -> None:
    """原地更新分支 JSON 文件：只覆盖 changes 中的键，其余保持不变。

    读入、更新、原子写回（缩进 2 格，末尾带换行），文件里其他键和它们的顺序都不变。
    题包的 task.py 用它改分支里的小型 JSON 配置。
    例：exam-block-sequencing 的 task.py 在 oracle_gap 取非默认值时执行 patch_json(directory / 'verifier/oracle_metrics.json', max_relative_gap=params['oracle_gap'])，
      结果只有 max_relative_gap 一行从 0.03 变成新值。
    走 write_json 而不是原地写入，是因为分支里的文件是原题的硬链接。
    """
    data = read_json(path)
    data.update(changes)
    write_json(path, data)


class InitialStateLayer(EnvLayer):
    """初始状态层基类：其他评测可继承覆写 `copy_task` / `write_instruction` / `prune_tests`。

    按 BenchFlow 题目目录的布局工作：原题目录下有 task.md、environment/（含 Dockerfile）、verifier/（test.sh 与 test_outputs.py）和 oracle/。
    apply() 的顺序是 copy_task → write_instruction → prune_tests：
    先有完整副本，再改题面，最后改测试脚本。
    """

    layer_name: ClassVar[LayerName] = INITIAL_STATE

    def __init__(self, agent_layer: AgentLayer | None = None):
        """绑定用于改写题面头时限的 AgentLayer。

        SkillsBenchTask 把同一个 AgentLayer 实例同时交给本层和 InteractionLayer：本层在 render_task_md 里调它的 set_timeout，
          交互层调它的 write_config，两边写出的配置出自同一个对象。
        """
        self.agent_layer = agent_layer or AgentLayer()

    def copy_task(self, ctx: LayerContext) -> None:
        """硬链接复制上游只读原题到目标分支目录。

        执行 cp -al <ctx.source>/. <ctx.directory>：分支里的每个文件都是原题文件的硬链接，不额外占空间，原题目录本身不被写入。
        代价有两点：两处必须在同一文件系统上；之后任何改动都必须"写新文件再替换"，原地写入会改到原题。
        cp 失败时抛 subprocess.CalledProcessError。
        """
        subprocess.run(["cp", "-al", f"{ctx.source}/.", str(ctx.directory)], check=True)

    def render_task_md(self, source: Path, instruction_body: str, timeout_sec: float | int | None = None) -> str:
        """组合原题 YAML 头（按需调整 agent.timeout_sec）与新题面正文。

        timeout_sec 为 None 时头原样使用。
        例：对 skillsbench/tasks/dialogue-parser 传 timeout_sec=1800，
          返回值与原 task.md 相比只有一行不同：agent 块下的 'timeout_sec: 900.0' 变成 'timeout_sec: 1800.0'，
          verifier 块下同名的 'timeout_sec: 900.0' 不受影响。
        分支 dialogue-parser-timeout-1800 的 task.md 就是这样写出来的。
        """
        head, _ = split_task_md((source / "task.md").read_text(encoding="utf-8"))
        if timeout_sec is not None:
            head = self.agent_layer.set_timeout(head, timeout_sec)
        return head + instruction_body

    def write_instruction(self, ctx: LayerContext) -> None:
        """将渲染好的题面写入分支 task.md。

        题面取 ctx.instruction，时限取 ctx.params 里的 agent_timeout_sec（题包声明了该维度时总有值）。
        用 write_text 落下一个新文件，原题的 task.md 不动；正文与原题相同时也是如此。
        """
        write_text(ctx.directory / "task.md", self.render_task_md(ctx.source, ctx.instruction, ctx.params.get("agent_timeout_sec")))

    def prune_tests(self, ctx: LayerContext) -> None:
        """按 manifest.scoring.goals 在 verifier/test.sh 中用 pytest -k 排除不要求的测试。

        "终点"（goal）是题包声明的验收范围：manifest.scoring.goals 是 {终点: 不再要求的测试名列表}。
        取当前 params['goal'] 对应的列表；列表为空，或题包没有 goal 维度（如 econ-detrending-correlation），不动任何文件。
        否则把 test.sh 里的 '/verifier/test_outputs.py' 换成 '-k "not (a or b …)" /verifier/test_outputs.py'，pytest 就不再跑这些测试。
        test_outputs.py 本身不删，排除只发生在运行时。

        例：分支 dialogue-parser-dot-only（goal=dot_only）的 goals.dot_only 列了 test_narrative_content、test_graph_logic、test_content_integrity、test_structural_integrity 四项，
          它的 test.sh 里 pytest 一行多出 -k "not (test_narrative_content or test_graph_logic or test_content_integrity or test_structural_integrity)"。
        原题 6 个测试函数剩 2 个，Oracle 验收记录里的 tests 也是 2。
        """
        excluded = list(ctx.manifest.get("scoring", {}).get("goals", {}).get(ctx.params.get("goal"), ()))
        if not excluded:
            return
        test_sh = ctx.directory / "verifier" / "test.sh"
        keep = f'-k "not ({" or ".join(excluded)})" /verifier/test_outputs.py'
        write_text(test_sh, test_sh.read_text(encoding="utf-8").replace("/verifier/test_outputs.py", keep))

    def remove_skills(self, directory: Path, skills: str | Iterable[str]) -> None:
        """删除分支 environment/skills/ 下指定的技能目录。

        skills 可以是一个技能名，也可以是多个名字的可迭代对象；目录不存在时静默跳过。
        删除只动分支里的目录项，技能文件作为原题的硬链接，原题不受影响。
        例：remove_skills(directory, 'timeseries-detrending') 删掉 environment/skills/timeseries-detrending，
          econ-detrending-correlation 的 skill=removed 要的就是这个结果。
        """
        for name in ([skills] if isinstance(skills, str) else skills):
            target = directory / "environment" / "skills" / name
            if target.exists():
                shutil.rmtree(target)

    def apply(self, ctx: LayerContext) -> None:
        """依次执行：复制原题 → 写 task.md → 裁剪终点测试。"""
        self.copy_task(ctx)
        self.write_instruction(ctx)
        self.prune_tests(ctx)
