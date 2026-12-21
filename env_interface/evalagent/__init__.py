"""评估 Agent（主动评测）：读被测模型的历史轨迹和经验，提出并构建新的分支环境，测试后结算信息增量。

一条命令跑完一轮（见 __main__.py）：

    卷宗 → 诊断 → 开方 → 构建 → 测试 → 结算
    dossier  diagnose  propose  build   test   settle

各模块的分工：
- evidence.py    证据层：原生试次目录 → 白名单证据包与试次索引；
- knowledge.py   三本账：缺口、经验、假设；
- dossier.py     卷宗：给评估 Agent 读的只读证据目录；
- agent.py       评估 Agent 的运行器（无头会话，权限由 .opencode/agents/ 下的定义约束）；
- prompts.py     四个阶段的提示词；
- prescriptions.py  缺口报告与处方的数据模型、引用核对；
- build.py       构建：在环境编辑器上物化分支并过门禁；
- testrun.py     测试：对照臂与难臂交替各跑 k 轮；
- settle.py      结算：判定信息增量、更新三本账、记发现与成本；
- round.py       把上面几步串成一轮。

本包只经 registry.api 驱动评测，源码和提示词里不写评测名、执行框架名和模型名：它们来自命令行参数、计划文件和试次记录。
"""
