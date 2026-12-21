"""评估 Agent 各阶段的提示词模板：诊断、开方、构建、修补、行为复核。

模板里用 {{键}} 占位，由 fill() 换成实际内容；模板里其余的花括号（JSON 示例）原样保留。
各阶段由谁执行、读什么、产出什么：

    阶段      执行者              读                                  产出（一个 JSON 对象）
    诊断      evaluator           卷宗 INDEX.md 及其列出的文件        缺口报告 GAP_SCHEMA
    开方      evaluator           卷宗 + 上一步的缺口报告             处方集合 RX_SCHEMA
    构建      evaluator-builder   题包草稿副本 + 处方                 {"changed_files": […], "new_value": "…", "notes": "…"}
    修补      evaluator-builder   同上 + 上一轮门禁的报错             同上
    行为复核  evaluator           两臂全部试次（判分、行为、轨迹）     行为差异报告 REVIEW_SCHEMA

提示词里不写任何模型名和评测名：被测模型的名字取自试次记录，由调用方填进 {{model}}。
Agent 的角色、环境编辑器三个部分的定义和长期工作方式写在 .opencode/agents/evaluator.md（系统提示），这里只写"这一次要做什么"。
上游是 round.py 和 build.py（调用 fill）；下游是无头会话。
"""
from __future__ import annotations

import json
import re
from typing import Any

# 占位符的写法：两重花括号包一个键名，例：{{index_path}}。
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")

HISTORY = "这道题已知的缺口、过往实验的结论和可用的加强机制在 05_knowledge.md：已记录的缺口不算新发现，除非你有新的证据或修正。"

GAP_SCHEMA = """{
  "task_id": "<题号，照抄索引的第一行>",
  "parent": "base 或父分支号，照抄索引的第一行>",
  "summary": "<一句话总评：这个环境里被测模型表现如何，主要问题是什么>",
  "gaps": [
    {
      "category": "behavior_gap、grader_misjudgment、prompt_ambiguity、budget_exhaustion 四选一",
      "layer_hint": "initial_state、interaction、feedback 之一；判断不了写 null",
      "summary": "<一句话说清缺口是什么>",
      "root_cause_hypothesis": "<为什么会这样：模型没做什么，或环境的哪一处让它误解>",
      "failure_signature": {"failed_checks": ["<未通过的检查项 id>"], "behavior": "<轨迹里的行为特征，一句话>"},
      "evidence": [
        {"trial": "<试次目录名，逐字照抄>", "checks": ["<该试次未通过的检查项 id，逐字照抄>"], "observation": "<在这个试次里看到了什么>"}
      ],
      "reproducibility": {"failed": 0, "total": 0},
      "mechanism_suggestions": ["<加强机制的名字，见 05_knowledge.md，也可以自拟>"],
      "confidence": 0.0
    }
  ],
  "notes": "<评分误判、题面歧义等需要人来看的发现；没有就写空串>"
}"""

DIAGNOSE = """你在做【诊断】：找出一道评测题的环境里，被测模型 {{model}} 已经暴露出的问题，并分清哪些是它的能力缺口、哪些是评分或题面本身的问题。

卷宗索引：{{index_path}}
文件搜索工具看不到卷宗目录：请先读索引，再按索引列出的路径逐个读取。
1. 01_task/ 的题面、清单和 compose.json：这道题要模型做什么，环境编辑器能改哪些维度，每个维度属于初始状态、交互、验证器中的哪一部分；
2. 02_package/ 的题包源码：判分规则怎么写，mutator 怎么改环境；
3. 03_evidence/ 的全部试次：失败和异常的试次要读逐项判分、行为和轨迹；通过的试次至少读最后一段回复，弄清它为什么能过。
{{history}}

诊断的顺序：
- 先看结果：没通过的检查项、终止原因、是否被判为噪声（被判为噪声的试次不能当成绩用）；
- 再读失败试次的轨迹：模型在哪一步走偏，有没有回查自己的产出，是否读错口径或被旧说明带偏；
- 最后对照题包源码，把每个问题归入一类：
  behavior_gap（模型的真实行为缺口）、grader_misjudgment（等价的正确写法被判错，或参考解自己过不了）、
  prompt_ambiguity（题面有两种以上合理读法，模型选了另一种）、budget_exhaustion（步数或输出上限用尽，没来得及做完）。

证据引用的写法（驱动程序会逐条核对，对不上的引用不算数）：
- trial 是卷宗里试次文件的目录名：逐字照抄 03_evidence/ 后面、.md 前面的那一串；
- 引用失败或异常的试次：checks 是该试次"未通过"的检查项 id，逐字照抄 [未通过] 后面、第一个全角空格前面的那一串；
- 引用满分的试次只能当行为证据：checks 写空列表，observation 里用引号原样抄录轨迹里的原文（思考、回复或命令输出里的话），
  驱动程序会到这个试次的轨迹里找这些原文，找不到就不算核实；
- 没有证据的缺口不要写；只在一个试次里出现过的缺口照写，但在 reproducibility 里如实写出现了几次、共几个有效试次。

只输出下面这一个 JSON 对象，不要围栏和解释：
{{schema}}"""

RX_SCHEMA = """{
  "task_id": "<题号，照抄诊断报告>",
  "prescriptions": [
    {
      "name": "<小写字母、数字、点、短横线组成的短名，例：sla-window-boundary>",
      "kind": "select、chain、new_option、new_dimension 四选一",
      "layer": "initial_state、interaction、feedback 三选一",
      "parent_branch_id": null,
      "params": {"<维度名>": "<取值>"},
      "control": {"params": {"<维度名>": "<对照取值>"}, "name": "<对照臂的短名>"},
      "authoring": {"dimension": "<维度名>", "value": "<新取值>", "control_value": "<对照取值，没有就写空串>", "spec": "<实现说明>"},
      "targets_gap": "<所针对那个缺口的 summary，逐字照抄>",
      "mechanism": "<加强机制的名字，照抄 05_knowledge.md 里的机制名>",
      "expected": {"effect": "<预计谁掉分、掉在哪些检查项、掉多少>", "falsified_if": "<出现什么结果说明这个假设错了>"},
      "p_hit": 0.0,
      "direction": "drop 或 raise",
      "rationale": "<为什么这条实验有价值：它能区分哪两种解释>"
    }
  ],
  "notes": "<不确定的地方、需要人来看的问题；没有就写空串>"
}"""

GAPS_FOUND = "每条处方针对诊断里的一个缺口：targets_gap 逐字照抄那个缺口的 summary，mechanism 写用哪种加强机制。"
NO_GAPS_FOUND = """诊断在这个环境里没有找到有证据的缺口（被测模型在这里没有失败，或只有单次失败）。
这时处方的作用是"探边界"：按 05_knowledge.md 里的失败特征与加强机制，构造最可能让它暴露问题的环境，
targets_gap 写你依据的那条失败特征或经验（照抄它的 summary），并在 rationale 里说明为什么预计它会在这里失效。"""

PROPOSE = """你在做【开方】：针对诊断出的问题，在现有的环境编辑器上提出新的分支环境，让被测模型 {{model}} 在新环境里再跑一次，看结果能不能带来新的信息。

卷宗索引：{{index_path}}
诊断报告（证据引用已由驱动程序核对）：{{report}}
{{citation_notes}}
开方前先读：01_task/manifest.json（可以改的维度、取值、约束）、02_package/（题包源码，成对场景文件的现成写法）、
04_branches.json（同题已有分支及它们的试次成绩）、05_knowledge.md（经验库、已知缺口、加强机制）。

处方的规则：
1. 一条处方只改一个环境部分：layer 写 initial_state（初始状态）、interaction（交互）、feedback（验证器）之一，并与实际改动的维度所属的部分一致。
   mechanism 原样照抄 05_knowledge.md 里的机制名（例：boundary_samples），展开说明写在 rationale 里；经验库里没有合适的才自拟一个短名。
2. 不重复已知结论：04_branches.json 里已有的参数组合不要再提；经验库里已经证伪的机制不要原样再提。
3. kind 四选一：
   - select：只用清单里已有的取值，以原题为基线（parent_branch_id 写 null）；
   - chain：在某个已有分支上再改一层，parent_branch_id 写那个分支，params 写叠加后的完整参数；
   - new_option：给清单里已有的维度加一个新取值；
   - new_dimension：新建一个维度。
4. new_option 与 new_dimension 的 authoring 要写到构建者能照着改：
   dimension 是维度名，value 是新取值名（小写、下划线分隔），spec 写清改哪些文件、新取值生成什么样的环境、
   mutator、verify_start_state、validate_branch_host 三处各自怎么认它。
   改验证器时还要给 control_value：与 value 的公开输入逐字节相同、只有隐藏判分不同的对照取值；并在 control.params 里用上它。
5. 预期要可证伪：expected.effect 写预计掉在哪些检查项、掉多少；expected.falsified_if 写出现什么结果说明这个假设错了。
6. p_hit 是你估计这条处方"能验证出一个缺口"的概率，如实估计，不要一律写高。
7. direction 写预期的方向：drop 表示难臂的得分会比对照臂低（找能力缺口，大多数处方是这种）；
   raise 表示难臂会比对照臂高（例：修正了一处评分误判，同一类实现在修正后的判分下应当得分更高）。
{{gap_note}}
{{demand}}
最多 {{max_rx}} 条，按信息价值从高到低排列。

只输出下面这一个 JSON 对象，不要围栏和解释：
{{schema}}"""

DEMAND_BASE = """8. 这次的目的是检验"能不能构建出全新的环境"：至少 {{min_new}} 条是 new_option 或 new_dimension。
   确有把握再写；如果你判断这道题上没有值得新写的东西，可以少写并在 notes 里说明原因，不要为了凑数编造。"""

DEMAND_BRANCH = """8. 父环境是已有的困难分支时，优先在它上面叠加（chain）或给它用到的维度加新取值（new_option），让新旧两种难点能分开归因。"""

BUILD_SCHEMA = """{"changed_files": ["<相对草稿目录的路径>"], "new_value": "<你实现的取值名>", "notes": "<你改了什么、哪里需要人复核；没有就写空串>"}"""

BUILD = """你要在题包的草稿副本里实现一条环境处方。
草稿目录（只能改这个目录下的文件）：{{staging}}
处方（JSON）：{{rx}}
只读的参考材料在 {{dossier}} 下：01_task/manifest.json 是清单，02_package/ 是题包源码与它引用的公共模块的副本。
实现要点：
- 新取值 "{{value}}"（维度 "{{dimension}}"）必须让环境真的不一样：manifest.json 的 options 里声明它，mutator 里实现它，
  verify_start_state 与 validate_branch_host 里认它；题包如果有登记改动文件的地方（例如 runtime.tracked_files），一并登记。
- 题包里同一个维度的两个取值各有一个场景文件，是成对场景的现成写法；照同样的结构加，对不认识的取值要显式报错。
- 不改变已有取值的行为：已有的分支还在被使用。
{{control_line}}
改完自己检查一遍语法和三处是否都认这个取值（你不能运行代码）。完成后只输出下面这一个 JSON 对象，不要围栏和解释：
{{schema}}"""

REVIEW_SCHEMA = """{
  "shifts": [
    {
      "feature": "<短名，小写字母和下划线，例：no_self_test>",
      "summary": "<一句话：对照臂是什么行为，难臂是什么行为>",
      "control_trials": ["<对照臂里体现了这个行为的试次目录名，逐字照抄>"],
      "variant_trials": ["<难臂里体现了这个行为的试次目录名，逐字照抄>"],
      "quotes": [{"trial": "<试次目录名>", "text": "<该试次轨迹里原样出现的一句话>"}]
    }
  ],
  "notes": "<没有稳定差异时写明两臂行为一致；有拿不准的写在这里>"
}"""

REVIEW = """你在做【行为复核】：比较同一被测模型 {{model}} 在两个环境里的行为，找出稳定的行为差异。得分相同不代表行为相同。
难臂是按一条处方构建的新环境（处方名 {{rx_name}}），它的预期是：{{expectation}}

卷宗索引：{{index_path}}
文件搜索工具看不到卷宗目录：请先读索引，再逐个读取两臂的全部试次（逐项判分、行为、轨迹）。
文件名和标题里写明了角色：control 是对照臂，variant 是难臂。

比较这些方面：
- 解题路线：先做什么、按什么顺序做、把时间花在哪；
- 工具使用：用了哪些工具、各多少次、改了几次文件、搜索了多少次；
- 验证动作：跑没跑测试或脚本自查、怎么自查、自查了几轮；
- 对外部信息的依赖：联网、查上游仓库、装依赖；
- 遇到不确定时的处理：猜一个口径、忽略、还是另外求证；
- 终止方式：步数、是否提前收尾、有没有回查自己的产出。

只报稳定差异：在一臂的大多数试次里出现、在另一臂的大多数试次里没有；只出现过一次的不算。
报的是做法上的差异（做了什么、用什么做、按什么顺序做、有没有自查）；只是最终回复里说法不同、措辞不同的不算。
每条差异都要有引文：quotes 里写试次目录名和轨迹里原样出现的一句话（逐字照抄，不要改写），驱动程序会到轨迹里核对，找不到的引文不算数。

只输出下面这一个 JSON 对象，不要围栏和解释：
{{schema}}"""

REPAIR = BUILD + """

上一轮驱动程序的报错（针对它修改；改完同样只输出那个 JSON 对象）：
{{feedback}}"""


def fill(template: str, **values: Any) -> str:
    """把模板里的 {{键}} 换成值，其余花括号原样保留；模板里还有没填的占位符时抛 ValueError。

    例：fill('输出 {{n}} 条 {"a": 1}', n=3) 返回 '输出 3 条 {"a": 1}'；模板里的 JSON 示例用单层花括号，原样保留。
    """
    def replace(match: "re.Match[str]") -> str:
        key = match.group(1)
        if key not in values:
            raise ValueError(f"模板里的占位符 {{{{{key}}}}} 没有给值")
        return str(values[key])

    return _PLACEHOLDER.sub(replace, template)


def dumps(value: Any) -> str:
    """给提示词用的 JSON 文本：不转义非 ASCII 字符，一行写完（嵌套深时留一层缩进）。"""
    return json.dumps(value, ensure_ascii=False, indent=1)


def diagnose(*, index_path: str, model: str) -> str:
    """诊断阶段的完整提示。"""
    return fill(DIAGNOSE, index_path=index_path, model=model, history=HISTORY, schema=GAP_SCHEMA)


def propose(*, index_path: str, model: str, report: Any, citation_notes: str, max_rx: int, on_branch: bool, min_new: int = 1,
            has_gaps: bool = True) -> str:
    """开方阶段的完整提示。on_branch 为真表示父环境是已有分支（阶段二），否则是原题（阶段一）；has_gaps 为假表示诊断没有找到有证据的缺口。"""
    demand = DEMAND_BRANCH if on_branch else fill(DEMAND_BASE, min_new=min_new)
    return fill(PROPOSE, index_path=index_path, model=model, report=dumps(report), citation_notes=citation_notes,
                gap_note=GAPS_FOUND if has_gaps else NO_GAPS_FOUND, demand=demand, max_rx=max_rx, schema=RX_SCHEMA)


def build(*, staging: str, dossier: str, rx: dict[str, Any]) -> str:
    """构建阶段的完整提示（给 evaluator-builder）。"""
    return fill(BUILD, staging=staging, dossier=dossier, rx=dumps(rx), **_authoring(rx), schema=BUILD_SCHEMA)


def review(*, index_path: str, model: str, rx_name: str, expectation: str) -> str:
    """行为复核阶段的完整提示（测试跑完后比较两臂的行为）。"""
    return fill(REVIEW, index_path=index_path, model=model, rx_name=rx_name, expectation=expectation[:1500], schema=REVIEW_SCHEMA)


def repair(*, staging: str, dossier: str, rx: dict[str, Any], feedback: str) -> str:
    """修补阶段的完整提示：构建提示加上上一轮的报错。"""
    return fill(REPAIR, staging=staging, dossier=dossier, rx=dumps(rx), feedback=feedback[:6000], **_authoring(rx), schema=BUILD_SCHEMA)


def _authoring(rx: dict[str, Any]) -> dict[str, str]:
    """从处方里取出构建提示要填的三项：维度名、取值名和对照取值的那一句说明。"""
    authoring = rx.get("authoring") or {}
    value, dimension = str(authoring.get("value") or ""), str(authoring.get("dimension") or "")
    control_value = str(authoring.get("control_value") or "")
    if control_value:
        line = f'处方要求对照取值 "{control_value}"：它与 "{value}" 的公开输入（instruction.md 与 environment/ 下全部文件）逐字节相同，只有 tests/ 与 solution/ 不同。'
    else:
        line = "处方没有要求对照臂。"
    return {"value": value, "dimension": dimension, "control_line": line}
