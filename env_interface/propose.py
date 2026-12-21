"""评测后编排：上一轮全部通过的题目太容易，让模型（opencode run）给出下一轮更难的参数方案，再做确定性校验。

这是统一接口里唯一调用模型的地方。
三个步骤，各对应一个函数：
  scan_passed(benchmark, jobs_dir)            扫描一轮评测的输出，找出"所有试次都拿到满分"的题目；
  build_prompt(...) + invoke_opencode(...)    把这些题的清单拼成提示词交给 opencode run，取回一个 JSON 数组；
  propose(...)                                用 editor.validate_plan 逐条校验方案；不合法时把报错作为反馈
                                              再问一次；合法后可选写成 YAML 文件，或直接物化成分支。

jobs_dir 是评测自己的输出目录（Harbor 的 jobs 目录）：每个原生试次一个目录，各带一份 result.json，
  例如 SkillsBench 的 output/example/2026-12-07/emkt-r1/pool-r2/ 下有

    2026-12-07__13-47-59/energy-market-pricing-hard-final__cee74d76/result.json
      → {"task_name": "energy-market-pricing-hard-final", "rewards": {"reward": 0.0}, ...}   得 0 分，不算通过

scan_passed 在另一个目录 output/example/2026-12-05/accept-new-2/econ-detrending-correlation-hard-final/ 上返回一项：run_name='econ-detrending-correlation-hard-final'、task_id='econ-detrending-correlation'、passed='1/1'，
  current_params 取自这个分支的 branch.json。

上游只有 __main__.py 的 propose 子命令。
下游是 registry.api（取适配器、读清单、物化分支）、editor.validate_plan 和命令行程序 opencode（环境变量 OPENCODE_BIN 可以把它换成别的可执行文件）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

import yaml

from .editor import validate_plan
from .registry import api
from .spec.schema import VariantSpec
from tools.records import read_json

# 从 opencode 的回答里取 JSON 数组：优先取 ```json ... ``` 围栏里的内容（第一个围栏）。
_FENCED_RE = re.compile(r"```(?:json)?\s*(\[.*?\])\s*```", re.S)
# 提示词模板里的占位符写成 {{key}}（双花括号），这样模板里示例 JSON 的单花括号不会被当成占位符。
_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")

# 给模型的提示词模板。
# 三个占位符 {{goal}}、{{error_feedback}}、{{context}} 由 build_prompt 填充，其余是固定文字：
# "隔离约定"是对模型的硬性要求（只在清单声明的维度里选，不改原始环境包和宿主机的 OpenCode 配置）；
# "输出格式"规定回答必须是一个 JSON 数组，每一项是一条 VariantSpec 的形状，invoke_opencode 按这个形状解析。
PROPOSE_PROMPT = """你是环境编辑器参数调配助手。以下题目上一轮全部通过（reward=1），请为下一轮选择更有区分度的参数配比。

## 隔离约定
- 只基于每道题 manifest.json 已声明的维度、选项与约束选择分支级参数，不改原始环境包。
- 绝不修改宿主机 harnesses/opencode/upstream/ 或 ~/.config/opencode/；模型通道（providers）由 run_skillbench 注入，分支 opencode.json 只放分支专属配置。

## 人类补充要求
{{goal}}

## 上一版校验反馈
{{error_feedback}}

## 输出格式
请只输出一个合法 JSON 数组（不要输出额外解释文字）：
[
  {"task_id": "<题号>", "name": "<变体后缀>", "params": {"<维度>": "<取值>"}, "reason": "<调配理由>"}
]

## 本轮全通过题目与环境包清单
{{context}}
"""


def _render_template(template: str, **values: str) -> str:
    """将一体化模板中的 `{{key}}` 占位符替换为对应变量值（不干扰模板中的 JSON 单花括号）。"""
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template)


def scan_passed(benchmark: str, jobs_dir: str | Path) -> list[dict[str, Any]]:
    """扫描单轮评测目录 jobs_dir 下全部 result.json，筛出所有试次均通过（reward >= 1）的题目上下文。

    从每份 result.json 取 task_name 和得分（rewards.reward，没有就取 verifier_result.rewards.reward）。
    同一个 task_name 的多个试次（重复运行）归并在一起，全部 >= 1.0 才算通过。
    task_name 往往是分支 ID：branches/<task_name>/branch.json 存在时，从里面还原出原题 ID（task_id）和这一轮的参数（current_params）；不是分支的就是原题，
      current_params 取清单的 defaults。
    Harbor 在 task_name 里带 "<benchmark>/" 前缀时去掉；不在评测题库里的名字（已删除的题）跳过。
    返回的每一项含 run_name（result.json 里的名字）、task_id、passed（如 '1/1'）、current_params、spec（TaskSpec）。
    jobs_dir 不是目录时抛 FileNotFoundError。
    """
    root = Path(jobs_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"评测输出目录不存在：{root}")

    stats: dict[str, list[float]] = {}
    for path in sorted(root.rglob("result.json")):
        data = read_json(path)
        name = data.get("task_name")
        rewards_obj = data.get("rewards") or (data.get("verifier_result") or {}).get("rewards") or {}
        reward = rewards_obj.get("reward")
        if name and reward is not None:
            stats.setdefault(name, []).append(float(reward))

    adapter = api.adapter(benchmark)
    known = {item["task_id"] for item in adapter.list_tasks()}
    service = getattr(adapter, "service", None)
    passed: list[dict[str, Any]] = []

    for run_name, rewards in sorted(stats.items()):
        if not rewards or not all(r >= 1.0 for r in rewards):
            continue
        task_id, current_params = run_name, None
        # 兼容 Harbor 在 task_name 中带 `<benchmark>/` 前缀的写法（如 workbuddy/<task_id>）。
        if task_id.startswith(f"{benchmark}/"):
            task_id = task_id[len(benchmark) + 1 :]
        # 若本轮跑的是分支，从 branch.json 还原原题 ID 与本轮参数。
        if service is not None and (service.branches_dir / task_id / "branch.json").is_file():
            branch = service.get_branch(task_id)
            task_id, current_params = branch["task_id"], branch["params"]
        if task_id not in known:
            continue
        spec = api.spec(benchmark, task_id)
        passed.append({
            "run_name": run_name,
            "task_id": task_id,
            "passed": f"{len(rewards)}/{len(rewards)}",
            "current_params": current_params or dict(spec.defaults),
            "spec": spec,
        })
    return passed


def build_prompt(
    passed_items: list[dict[str, Any]],
    *,
    goal: str = "",
    error_feedback: str = "",
    template: str = PROPOSE_PROMPT,
) -> str:
    """用一体化模板 PROPOSE_PROMPT 替换 `{{goal}}` / `{{error_feedback}}` / `{{context}}` 生成完整提示词。

    context 是一段 JSON：passed_items 的每一项去掉 spec 对象，另加 manifest（spec.to_manifest() 的紧凑清单），让模型看到每道题声明了哪些维度、选项和约束。
    goal、error_feedback 为空时分别填"无"和"无（首次生成）"。
    例：对模块说明里的 accept-new-2 目录，build_prompt(items, goal='加难但不改评分口径') 的 context 是
        [{"run_name": "econ-detrending-correlation-hard-final", "task_id": "econ-detrending-correlation",
          "passed": "1/1", "current_params": {...}, "manifest": {...}}]
    """
    context = [{**{k: v for k, v in item.items() if k != "spec"}, "manifest": item["spec"].to_manifest()} for item in passed_items]
    return _render_template(
        template,
        goal=goal or "无",
        error_feedback=error_feedback or "无（首次生成）",
        context=json.dumps(context, ensure_ascii=False, indent=2),
    )


def invoke_opencode(prompt: str, *, model: str | None = None) -> list[VariantSpec]:
    """调用 `opencode run --standalone --auto`，提取并校验其输出的 `list[VariantSpec]` JSON 数组。

    命令是 <opencode> run --standalone --auto [--model <model>] <提示词>，同步等它结束。
    opencode 不在 PATH 上时抛 OSError；它以非零退出码结束时 subprocess.run 抛 CalledProcessError——这个异常不在 __main__.py 捕获的四类里，
      所以这种失败会带 traceback 退出，而不是 JSON 错误。
    从回答里取数组分两步：先找 ```json ... ``` 围栏里的；找不到再截取第一个 "[" 到最后一个 "]" 之间的文本。
    取到的不是非空列表抛 ValueError；每一项按 VariantSpec 校验（字段不对时 Pydantic 抛 ValidationError）。
    """
    cmd = [os.environ.get("OPENCODE_BIN", "opencode"), "run", "--standalone", "--auto"]
    if model:
        cmd.extend(["--model", model])
    text = subprocess.run([*cmd, prompt], capture_output=True, text=True, check=True).stdout.strip()
    match = _FENCED_RE.search(text)
    if match:
        raw = match.group(1)
    else:
        start, end = text.find("["), text.rfind("]")
        if start == -1 or end <= start:
            raise ValueError(f"opencode run 输出中未找到 JSON 数组：{text[:300]}")
        raw = text[start : end + 1]
    data = json.loads(raw)
    if not isinstance(data, list) or not data:
        raise ValueError("AI 返回的方案应为非空 JSON 数组")
    return [VariantSpec.model_validate(item) for item in data]


def propose(benchmark: str, jobs_dir: str | Path, *, goal: str = "", model: str | None = None, out_path: str | Path | None = None, apply: bool = False) -> dict[str, Any]:
    """扫描全通过题 → 调 `opencode run` → `validate_plan` 校验（冲突重试 1 次）→ 可选保存 YAML 或直接物化分支。

    返回五个键：
    - status：'skipped'（没有全通过的题，后面几步都不做）、'proposed'（只给出方案）、'applied'（已物化分支）；
    - passed_tasks：全通过的题目 ID；plan：模型给出的方案列表（VariantSpec 的字典形式）；
    - variants：validate_plan 的结果；created_branches：apply=True 时新建的分支 ID，否则是空列表。
    校验不过时把错误文本作为 error_feedback 再问模型一次；第二次仍不过，ValueError 直接向上传给命令行。
    out_path 给了就把方案写成 YAML（上级目录不存在会创建）。
    apply=True 时逐条调 api.materialize：分支名用方案的 variant，recipe 里记 variant、reason 和 source_jobs_dir。
    """
    passed_items = scan_passed(benchmark, jobs_dir)
    if not passed_items:
        return {"status": "skipped", "reason": "jobs_dir 中没有全通过的可调优题目", "passed_tasks": []}

    load_spec = lambda tid: api.spec(benchmark, tid)
    variants_spec = invoke_opencode(build_prompt(passed_items, goal=goal), model=model)
    try:
        checked = validate_plan(load_spec, variants_spec)
    except ValueError as err:
        # 第一版方案里有不合法的组合：把报错原文喂回模型，让它只在清单声明的维度和约束里重选。
        # 只重试一次。
        variants_spec = invoke_opencode(build_prompt(passed_items, goal=goal, error_feedback=str(err)), model=model)
        checked = validate_plan(load_spec, variants_spec)

    plan_dump = [v.model_dump(exclude_none=True) for v in variants_spec]
    if out_path:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(yaml.safe_dump(plan_dump, allow_unicode=True, sort_keys=False), encoding="utf-8")

    created = [
        api.materialize(
            benchmark, item["task_id"], selection=item["params"], name=item["variant"],
            recipe={"variant": item["variant"], "reason": item.get("reason", ""), "source_jobs_dir": str(jobs_dir)},
        )
        for item in (checked if apply else ())
    ]
    return {
        "status": "applied" if apply else "proposed",
        "passed_tasks": [i["task_id"] for i in passed_items],
        "plan": plan_dump,
        "variants": checked,
        "created_branches": [b["branch_id"] for b in created],
    }
