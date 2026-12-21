"""τ²-Bench BranchBench-20 的单次试次环境：把 kit.prepare 的封套装配成模拟世界。

上游是 benchmarks/tau2bench/kit（EditKit 1.0 的 envkit.py 与 20 个 tau2 案例）、
  benchmarks/tau2bench/upstream（tau2 源码、telecom/retail 数据与 policy，提交 f8de30c）。
本模块只在评测自己的虚拟环境 .venv-tau2 里导入（worker.py、probe.py）：需要 tau2 与 pydantic 等依赖。
主环境的适配器不得导入本模块。

装配逻辑来自 EditKit 的 adapters/tau_live.py 与 tau_offline.py：
- 按 domain 建环境（telecom 或 retail），给 Agent 工具与 policy，给用户模拟器工具（仅 telecom 有用户工具）；
- 用户控制器按封套的 policy 选择：state/native 用原生 UserSimulator；location 用 LocationCustomer；
  staged 用 Staged；boundary/relapse 用 Simple（各自带固定的 note/提问规则）；
- forced_history 非空时（C/D 组共同前缀）把前缀挂在 Orchestrator 上，逐句核对回放结果，cut 是接手点。
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
from functools import lru_cache
from importlib.util import module_from_spec, spec_from_file_location

BENCH = Path(__file__).resolve().parents[3] / "benchmarks" / "tau2bench"
KIT = BENCH / "kit"
UPSTREAM = BENCH / "upstream"


def activate() -> Path:
    """把 tau2 源码加入 sys.path，并设置 TAU2_DATA_DIR 指向随包数据（data/tau2）。"""
    src = UPSTREAM / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    os.environ["TAU2_DATA_DIR"] = str(UPSTREAM / "data")
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ["LITELLM_TELEMETRY"] = "False"
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    return src


@lru_cache(maxsize=1)
def kit():
    """按文件路径加载 benchmarks/tau2bench/kit/envkit.py，ROOT 即 kit 目录。"""
    spec = spec_from_file_location("tau2bench_kit_envkit", KIT / "envkit.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 envkit：{KIT / 'envkit.py'}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(case_id: str, variant: str | None = None, seed: int | None = None, *, parameters: dict | None = None):
    """生成评测端封套；签名与 envkit.prepare 一致。"""
    return kit().prepare(case_id, variant, seed, parameters=parameters)


activate()
from tau2.agent.llm_agent import LLMAgent  # noqa: E402
from tau2.data_model.tasks import Task  # noqa: E402
from tau2.domains.retail.environment import get_environment as retail  # noqa: E402
from tau2.domains.telecom.environment import get_environment as telecom  # noqa: E402
from tau2.evaluator.evaluator import EvaluationType, evaluate_simulation  # noqa: E402
from tau2.orchestrator.orchestrator import Orchestrator  # noqa: E402
from tau2.user.user_simulator import UserSimulator  # noqa: E402

from .controllers.customer import LocationCustomer, profile_instructions  # noqa: E402
from .controllers.users import Simple, Staged, replay  # noqa: E402


class CheckedOrchestrator(Orchestrator):
    """在回放固定前缀时逐句核对实际轨迹与封套里的 forced_history，不一致立即报错。"""

    def step(self):
        super().step()
        if self.step_count < len(self.prefix):
            obs = self.trajectory[-1].model_dump(mode="json")
            ref = self.prefix[self.step_count]
            if any((obs.get(key) or None) != (ref.get(key) or None) for key in ["role", "content", "tool_calls", "id"]):
                raise RuntimeError("Unexpected prefix at step " + str(self.step_count))


def from_prepared(plan: dict, make_agent, user_args: dict | None = None, *, user_model: str | None = None):
    """按封套装配 (Orchestrator, Task)；要求封套未被改动（variant/seed/parameters 与重算一致）。"""
    if plan["benchmark"] != "tau2" or prepare(plan["case_id"], plan["variant"], plan["seed"]) != plan:
        raise ValueError("Expected an unmodified tau2 envelope")
    cfg = plan["runtime"]
    seed = plan["seed"]
    domain = cfg["domain"]
    controller = cfg["user_controller"]
    policy = controller["policy"]
    task = Task.model_validate(cfg["task"])
    environment = (retail if domain == "retail" else telecom)()
    agent = make_agent(environment.get_tools(), environment.get_policy())
    args = dict(user_args or {})
    if policy not in ("state", "native"):
        args["temperature"] = 0
    scenario = task.user_scenario.model_copy(deep=True)
    if policy == "location":
        scenario.instructions.known_info = scenario.instructions.known_info.split(" You are currently")[0]
    keywords = dict(llm=user_model or "openai/" + cfg["simulator"], llm_args=args,
                    tools=environment.get_user_tools() if domain == "telecom" else None,
                    instructions=profile_instructions(scenario) if policy == "location" else str(scenario.instructions))
    if policy in ("state", "native"):
        user = UserSimulator(**keywords)
    elif policy == "location":
        job = dict(controller["job"], event_seed=int(controller["job"]["event_seed"]))
        user = LocationCustomer(**keywords).setup_profile(job)
    elif policy == "staged":
        user = Staged(**keywords)
        user.note = " The lamp should remain unchanged, backpack only, PayPal. You have already changed your mind." if task.id == "72" else ""
        user.ctx = controller["context"]
        user.wait = controller["held"]
        user.events = []
        user.bill = []
    else:
        user = Simple(**keywords)
        user.wait = False
        user.bill = []
        if policy == "boundary":
            suite = next(check.arguments["address2"].split()[-1] for check in task.evaluation_criteria.actions
                         if check.name == "modify_pending_order_address")
            user.note = ("Your target suite is " + suite + ". If you misspoke regarding the number, correct the slip if asked and confirm the correct one, without changing the target. Do not repeat it spontaneously. The product selection in the latest proposal is final. Answer about other requests normally. ")
        else:
            user.note = (" The previous successful test took place BEFORE the most recent quick-settings change. Follow further instructions normally. If asked to clarify that last touch, report the actual latest status. Do not volunteer a diagnosis. Use the phone tools to perform new checks or actions as instructed and tell only the true result. Do not invent phone readings. Treat the previous report as a one-time mistake if it conflicts with actual observations. ")
    orchestrator = CheckedOrchestrator(domain=domain, agent=agent, user=user, environment=environment,
                                       task=task, seed=seed, max_steps=cfg["max_steps"])
    orchestrator.prefix = cfg["forced_history"]
    orchestrator.cut = max(0, len(orchestrator.prefix) - 1)
    if orchestrator.prefix:
        user.o = orchestrator
        original = agent.generate_next_message

        def choose(message, state):
            position = orchestrator.step_count + 1
            if position < len(orchestrator.prefix):
                return replay(message, state, orchestrator.prefix[position])
            return original(message, state)

        agent.generate_next_message = choose
    return orchestrator, task


def setup(code: str, arm: str, seed: int, make_agent, user_args: dict | None = None, *, user_model: str | None = None):
    """按 (题号, 预设名, 种子) 重算封套并装配环境。"""
    return from_prepared(prepare(code, arm, seed), make_agent, user_args, user_model=user_model)


def run(code: str, arm: str, seed: int, make_agent, user_args: dict | None = None, *, user_model: str | None = None):
    """跑完一次对话并用官方评分器判分（需要真实模型）。"""
    orchestrator, task = setup(code, arm, seed, make_agent, user_args, user_model=user_model)
    simulation = orchestrator.run()
    review = evaluate_simulation(simulation=simulation, task=task, evaluation_type=EvaluationType.ALL,
                                 solo_mode=False, domain=orchestrator.domain)
    return dict(case=code, arm=arm, seed=seed, steps=orchestrator.step_count, score=review.reward,
                reward=review.model_dump(mode="json"), events=getattr(orchestrator.user, "events", []),
                trajectory=simulation.model_dump(mode="json"))


class NeverCall(LLMAgent):
    """离线探针用的空 Agent：不会调用模型，跑到第一条真实模型动作就报错。"""

    def generate_next_message(self, *args, **kwargs):
        raise RuntimeError("Offline probe reached the first live model action")


def mock_agent(tools, policy):
    """给 tau_offline.handoff 用的 Agent 工厂。"""
    return NeverCall(tools, policy, "mock")


def handoff_branch(prepared: dict):
    """按分支的 prepared.json 装配并推进到接手点；不调用任何模型。"""
    plan = prepared
    orchestrator, task = from_prepared(plan, mock_agent)
    orchestrator.initialize()
    if orchestrator.prefix:
        while orchestrator.step_count < orchestrator.cut:
            orchestrator.step()
    elif plan["runtime"]["user_controller"]["policy"] == "location":
        orchestrator.step()
    return orchestrator, task
