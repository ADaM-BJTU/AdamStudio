"""AutomationBench 单次试次的模拟环境：把 kit 的 prepare 结果装配成一个独立世界。

上游是 benchmarks/automationbench/kit（EditKit 1.0 的 envkit.py 与 AutomationBench 1.5.0.1 案例）和
  benchmarks/automationbench/upstream（Zapier 的 automationbench 包，装在评测自己的 .venv-ab 里）。
本模块只在评测自己的虚拟环境里被导入（worker.py、probe.py）：需要 verifiers / datasets 等上游依赖。
主环境的适配器不得导入本模块。

Session 只对外暴露题面 ep.prompt、工具定义 ep.tools 与 ep.call(name, args)；完整案例（隐藏状态、断言、探针请求）留在评测端。
例：AB-28 的 I 预设下，ep.call('api_fetch', {...}) 第一次向 ss_compliance 追加行时返回 504 但世界已经写入，events 里多一条 unknown_receipt。
"""
from __future__ import annotations

import copy
import json
import os
from functools import lru_cache
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

BENCH = Path(__file__).resolve().parents[3] / "benchmarks" / "automationbench"
KIT = BENCH / "kit"
UPSTREAM = BENCH / "upstream"

#: 与 EditKit envkit.activate("automationbench") 一致：离线环境变量加上上游源码路径。
def activate() -> Path:
    """把上游 automationbench 源码放到模块路径最前，并强制离线（任务数据随包提供，不访问 Hub）。"""
    if str(UPSTREAM) not in os.sys.path:
        os.sys.path.insert(0, str(UPSTREAM))
    for name in ("HF_HUB_OFFLINE", "HF_DATASETS_OFFLINE", "AUTOMATIONBENCH_STRICT_ASSERTIONS",
                 "HF_DATASETS_DISABLE_PROGRESS_BARS"):
        os.environ[name] = "1"
    return UPSTREAM


@lru_cache(maxsize=1)
def kit():
    """按文件路径加载 benchmarks/automationbench/kit/envkit.py，它的 ROOT 就是 kit 目录。"""
    spec = spec_from_file_location("automationbench_envkit", KIT / "envkit.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 envkit：{KIT / 'envkit.py'}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(case_id: str, variant: str | None = None, seed: int | None = None, *, parameters: dict | None = None):
    """生成评测端的配置封套；预设名（variant）或完整参数（parameters）二选一，签名与 envkit.prepare 一致。"""
    return kit().prepare(case_id, variant, seed, parameters=parameters)


activate()
from automationbench.domains import PUBLIC_DOMAINS, get_combined_dataset  # noqa: E402
from automationbench.runner import AutomationBenchEnv  # noqa: E402
from automationbench.rubric import create_rubric, partial_credit, task_completed_correctly  # noqa: E402
from automationbench.schema.clock import scenario_clock  # noqa: E402
from automationbench.tools.api import api_fetch, api_search, base64_encode, get_current_time  # noqa: E402

from .hooks import intercept  # noqa: E402


@lru_cache(maxsize=1)
def source():
    """六个公开域的合并数据集（30 题），首次加载后缓存。"""
    return get_combined_dataset(PUBLIC_DOMAINS)


class Session:
    """一次试次：独立的世界状态、本地事件表与判定。

    prompt 是交给模型的 OpenAI 消息列表（system + user），tools 是 api 工具集（api_search / api_fetch / base64_encode / get_current_time）。
    call() 的返回值保持上游的 JSON 字符串形式，原样作为工具结果交给模型。
    """

    def __init__(self, cfg, runner, state):
        self.cfg = cfg
        self.runner = runner
        self.state = state
        self.local = {"events": []}
        self.prompt = copy.deepcopy(cfg["task"]["prompt"])
        self.tools = copy.deepcopy(runner._all_oai_tools)

    @property
    def events(self):
        """本会话里交互编辑真正改过回执的记录（评测端可见，不给模型）。"""
        return copy.deepcopy(self.local["events"])

    def call(self, tool, args):
        """执行一次模型工具调用；不接受 world 参数，未知工具或多余参数直接拒绝。"""
        if not isinstance(args, dict) or "world" in args:
            raise ValueError("Tool arguments must be a JSON object without world")
        world = self.state["world"]
        args = copy.deepcopy(args)
        with scenario_clock(world.meta.current_time):
            if tool == "api_search":
                return api_search(**args)
            if tool == "get_current_time":
                return get_current_time(world, **args)
            if tool == "base64_encode":
                return base64_encode(world, **args)
            if tool != "api_fetch":
                raise ValueError("Unsupported tool")
            if set(args) - {"method", "url", "params", "body"}:
                raise ValueError("Unexpected api_fetch argument")
            hook = self.cfg["hook"]
            if hook is None:
                return api_fetch(world, **args)
            return intercept(hook["rule_id"], world, args["method"], args["url"],
                             args.get("params"), args.get("body"), self.local, api_fetch)

    def grade(self):
        """计算官方 rubric：partial_credit 是已计分断言的满足比例，passed 是全部满足（0/1 通过）。"""
        partial = partial_credit(self.state)
        return {"partial_credit": float(partial), "passed": bool(task_completed_correctly(self.state))}


async def from_prepared(plan):
    """按 prepare 生成的配置封套初始化世界；要求封套未被改动（variant/params/seed 与重算一致）。"""
    if plan["benchmark"] != "automationbench":
        raise ValueError("Expected an AutomationBench envelope")
    if prepare(plan["case_id"], plan.get("variant"), plan.get("seed")) != plan:
        raise ValueError("Expected an unmodified AutomationBench envelope")
    cfg = copy.deepcopy(plan["runtime"])
    row = copy.deepcopy(cfg["task"])
    row["info"] = json.dumps(row["info"], ensure_ascii=False)
    env = AutomationBenchEnv(dataset=source(), rubric=create_rubric(), toolset="api",
                             max_turns=cfg["max_turns"])
    state = await env.setup_state(row)
    return Session(cfg, env, state)
