"""四层通用环境装配：基类 EnvLayer 与 LayerContext，以及四层的默认实现。

"四层参数"指 manifest 里每个维度所属的层：initial_state（输入数据、题面、技能与验收终点）、interaction（运行中的信息反馈）、feedback（交付后的障碍机关）、agent（OpenCode 配置与时限）。
本包把"按参数改写一个分支目录"拆成四个对象，由各评测的任务服务组合。
上游是 BranchService._build 建出的临时目录 branches/.build-<随机>/<分支>/ 和一份 LayerContext；四层只往 ctx.directory 里写，
  写完由 BranchService 写入 branch.json 再整目录改名发布。
分支里的文件是原题的硬链接，所以所有写入都走 tools.records 的原子替换。

钩子的调用顺序以 SkillsBench 为例（题包的 task.py 继承 DefaultTask）：
  1. generate() 先调 prepare()：initial_state.apply（复制原题 → 写 task.md → 按终点裁剪测试），再 agent.apply；
  2. task.py 自己做个别改动，例如删除 environment/skills/ 下的技能；
  3. 调 feedback()：feedback.install 先装障碍机关，再委托 interaction.install_plugin 装 OpenCode 插件。
WorkBuddy 的任务服务走自己的 apply_layers，按 initial_state → interaction → feedback → agent 逐个调 apply()。

以分支 econ-detrending-correlation-hard-final 为例（skill=removed、environment_note=misleading、input_revision=once、feedback=disturb-final-3），
  分支目录里各文件的来历是：

    task.md                    initial_state：原题的 YAML 头（时限按 agent_timeout_sec 改写）+ 题面正文
    verifier/test.sh           本题没有 goal 维度，未改写；有终点排除时由 initial_state 插入 pytest -k
    environment/skills/        timeseries-detrending 已被 task.py 删除，目录空着
    environment/env-feedback/  feedback：rule.py、note.txt、watch.sh、fx-watch.list、fx-policy
    environment/env-plugin/    interaction：plugin/{index.ts,type.ts,package.json} 与 plugin/tasks/<题号>/ 下的规则
    environment/opencode.json  interaction 调 agent.write_config 合并写入 plugins
    environment/Dockerfile     feedback 追加 # env-feedback 段，interaction 追加 # env-mislead 段

没列出的文件（environment/ 下的数据、verifier/test_outputs.py、oracle/）是原题的硬链接，没有层改写；
branch.json 与 acceptance.json 由 BranchService 写，不属于四层。
"""
from .agent import AgentLayer
from .base import EnvLayer, LayerContext
from .feedback import FeedbackLayer
from .initial_state import InitialStateLayer, patch_json, split_task_md
from .interaction import InteractionLayer

__all__ = [
    "AgentLayer",
    "EnvLayer",
    "FeedbackLayer",
    "InitialStateLayer",
    "InteractionLayer",
    "LayerContext",
    "patch_json",
    "split_task_md",
]
