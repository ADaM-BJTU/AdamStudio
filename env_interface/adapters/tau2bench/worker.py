"""τ²-Bench BranchBench-20 的后台 worker：在评测自己的虚拟环境里驱动一次对话并用官方评分器判分。

由 Tau2BenchService.run 以独立会话启动（用 .venv-tau2 的 Python，因为要导入 tau2 与 litellm）：
    python -B -m env_interface.adapters.tau2bench.worker <运行目录>

步骤：
1. 读 run.json 与提交时冻结的 plan.json（envkit.prepare 的封套），把状态改为 running；
2. 按 config.json 的 agent_model 造 LLMAgent（被测客服 Agent），user_model 作为用户模拟器模型，
   被测模型与用户模拟器的凭据都从对应的环境变量取（只记变量名，不写进记录或日志）；
3. 重复 repeats 次：每次新建 orchestrator，跑 orch.run() 得到 SimulationRun，再用 tau2 官方
   evaluate_simulation(EvaluationType.ALL, solo_mode=False, domain=...) 判分；
4. 把每条 simulation（附 reward_info 与 trial 序号）写进 native/results.json，
   为每个试次在 native/trials/<题号>-trial-<序号>/ 写出 trial.json 并采集效率指标（metrics.json）；
5. 把试次记录与汇总写进 run.json，状态写 completed；任何异常把 run.json 写 error 并抛出，详情落在 launch.log。

凭据由项目根 .env 提供但本模块不读 .env：运行时环境里已有对应变量。
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

from tools.records import now, read_json, write_json

from ...core.runs import finish
from loguru import logger

logger.remove()

from . import metrics as trial_metrics
from . import results as native_results
from .environment import EvaluationType, LLMAgent, evaluate_simulation, from_prepared
from .service import config, models


def make_agent_factory(agent_cfg: dict, api_key: str):
    """返回 from_prepared 需要的 Agent 工厂：用配置里的模型建一个 LLMAgent。"""
    def build(tools, policy):
        args = {**agent_cfg.get("args", {}), "api_base": agent_cfg["api_base"], "api_key": api_key}
        return LLMAgent(tools, policy, agent_cfg["litellm_model"], args)
    return build


def run_trial(plan: dict, agent_cfg: dict, user_cfg: dict, agent_key: str, user_key: str, trial_index: int) -> dict:
    """跑一遍用例并判分，返回可写进 results.json 的 simulation 字典（含 trial 序号）。"""
    user_args = {**user_cfg.get("args", {}), "api_base": user_cfg["api_base"], "api_key": user_key}
    orchestrator, task = from_prepared(
        plan,
        make_agent_factory(agent_cfg, agent_key),
        user_args,
        user_model=user_cfg["litellm_model"],
    )
    simulation = orchestrator.run()
    review = evaluate_simulation(
        simulation=simulation,
        task=task,
        evaluation_type=EvaluationType.ALL,
        solo_mode=False,
        domain=orchestrator.domain,
    )
    simulation = simulation.model_copy(update={"reward_info": review, "trial": trial_index})
    data = simulation.model_dump(mode="json")
    data["trial"] = trial_index
    return data


def main(directory: Path) -> None:
    record = read_json(directory / "run.json")
    record.update(status="running", pid=os.getpid(), started_at=now())
    write_json(directory / "run.json", record)
    try:
        cfg = config()
        agent_cfg, user_cfg = models()
        agent_key = os.environ.get(agent_cfg["api_key_env"])
        user_key = os.environ.get(user_cfg["api_key_env"])
        if not agent_key:
            raise RuntimeError(f"缺少模型凭据环境变量：{agent_cfg['api_key_env']}")
        if not user_key:
            raise RuntimeError(f"缺少用户模拟器凭据环境变量：{user_cfg['api_key_env']}")
        # litellm 的 openai/ 通道在未显式传 api_key/api_base 时也读这两个变量；这里一并设好。
        os.environ["OPENAI_API_KEY"] = agent_key
        os.environ["OPENAI_API_BASE"] = agent_cfg["api_base"]
        # 有的模型通道直连不通，要经通道（envscaler/shared/llm.yaml）里 proxy_url 写的代理访问：
        # 例：通道写 http://proxy.invalid:8080，而 worker 继承的环境里没有 HTTP_PROXY，
        # httpx 读这两个变量，所以在这里补上（已经设了就尊重外部环境）。
        proxy = agent_cfg.get("proxy_url") or user_cfg.get("proxy_url")
        if proxy:
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                os.environ.setdefault(name, proxy)
        plan = read_json(directory / "plan.json")
        repeats = int(record["config"].get("repeats", 1))
        simulations = [
            run_trial(plan, agent_cfg, user_cfg, agent_key, user_key, index)
            for index in range(repeats)
        ]
        native_dir = directory / "native"
        write_json(native_dir / "results.json", {
            "benchmark": "tau2bench",
            "case_id": plan["case_id"],
            "variant": plan["variant"],
            "seed": plan["seed"],
            "task_id": record["task_id"],
            "simulations": simulations,
        })
        rows = native_results.read_rows(native_dir, record["task_id"], repeats)
        try:
            trial_metrics.record_trials(directory, record, rows)
        except Exception as exc:  # 效率指标写不出来不影响评分，只留一行日志
            print(f"效率指标未写出：{type(exc).__name__}: {exc}", flush=True)
        passed = sum(1 for row in rows if row["reward"] == 1 and not row["error"])
        finish(
            directory,
            record,
            "completed",
            results=rows,
            summary={"attempted": len(rows), "requested": repeats, "passed": passed},
        )
    except Exception as exc:
        finish(directory, record, "error", error=f"{type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__":
    main(Path(sys.argv[1]))
