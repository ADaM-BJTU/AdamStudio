"""读取 BranchBench-20 原生运行结果，整理成统一接口的试次记录与轨迹统计。

worker 每次运行写出：

    output/runs/<run_id>/native/results.json     {"simulations": [simulation, ...]}，每条是 tau2 SimulationRun 的 model_dump + reward_info
    output/runs/<run_id>/native/trials/<试次>/trial.json   效率指标采集中间件（见 metrics.py）

每条 simulation 有 id、task_id、trial、messages（含 tool_calls 与 usage）、reward_info.reward、termination_reason 和起止时间。
本模块不依赖 tau2 包，只用标准库读 JSON。
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any

ERROR_TERMINATIONS = {
    "timeout",
    "infrastructure_error",
    "agent_error",
    "user_error",
    "unexpected_error",
    "context_window_exceeded",
    "max_steps",
    "too_many_errors",
}


def results_path(native_dir: Path) -> Path | None:
    """找到一次运行的原生结果文件 native/results.json。"""
    direct = Path(native_dir) / "results.json"
    if direct.is_file():
        return direct
    for path in sorted(Path(native_dir).rglob("results.json")):
        if path.is_file():
            return path
    return None


def simulation_sources(path: Path) -> list[tuple[Path, int, dict[str, Any]]]:
    """列出原生结果里的每条 simulation，返回 [(文件路径, 列表下标, simulation)]。

    两种原生布局：
    - 单文件（本评测 worker 写出的现行布局）：results.json 的 simulations 是列表，下标就是它在列表里的位置；
    - 目录格式（旧版 tau2 的写法，保持兼容）：results.json 只有元信息，试次在旁边的 simulations/<id>.json，每条是单试次文件，下标记 0。
    例：results.json 的 simulations 有 2 条时返回 [(results.json, 0, sim0), (results.json, 1, sim1)]；
      目录格式有 sim-a.json、sim-b.json 时返回 [(…/simulations/sim-a.json, 0, sim-a), (…/simulations/sim-b.json, 0, sim-b)]。
    """
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return []
    listed = data.get("simulations")
    if isinstance(listed, list):
        return [(path, index, sim) for index, sim in enumerate(listed) if isinstance(sim, dict)]
    if data.get("messages") is not None:
        return [(path, 0, data)]
    folder = path.parent / "simulations"
    rows: list[tuple[Path, int, dict[str, Any]]] = []
    if folder.is_dir():
        for file in sorted(folder.glob("*.json")):
            item = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(item, dict) and (item.get("messages") is not None or item.get("id")):
                rows.append((file, 0, item))
    return rows


def simulations(path: Path) -> list[dict[str, Any]]:
    """读取原生结果里的 simulations 列表（单文件或目录格式都按文件顺序展开）。"""
    return [sim for _, _, sim in simulation_sources(path)]


def trial_name(task_id: str, index: int) -> str:
    """统一接口里一次试次的标识：<题号>-trial-<序号>。"""
    return f"{task_id}-trial-{index}"


def _messages(sim: dict[str, Any]) -> list[dict[str, Any]]:
    messages = sim.get("messages")
    return messages if isinstance(messages, list) else []


def tool_names(sim: dict[str, Any]) -> list[str]:
    """按发生顺序返回一个 simulation 里助手发出的工具名。"""
    names: list[str] = []
    for message in _messages(sim):
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            if isinstance(call, dict) and call.get("name"):
                names.append(str(call["name"]))
    return names


def tokens(sim: dict[str, Any]) -> tuple[int, int]:
    """汇总被测 Agent 的回复（role 为 assistant 的消息）带的 input/output token 数；没有 usage 时返回 (0, 0)。"""
    input_tokens = 0
    output_tokens = 0
    for message in _messages(sim):
        if message.get("role") != "assistant":
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        input_tokens += int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        output_tokens += int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return input_tokens, output_tokens


def reward_of(sim: dict[str, Any]) -> Any:
    info = sim.get("reward_info")
    if isinstance(info, dict):
        return info.get("reward")
    return None


def error_of(sim: dict[str, Any]) -> str | None:
    """判断一个试次是否应当算错误；返回错误文本或 None。"""
    reward = reward_of(sim)
    reason = sim.get("termination_reason")
    if reward is None:
        return str(reason) if reason else "评分缺失"
    if reason in ERROR_TERMINATIONS:
        return str(reason)
    return None


def read_rows(native_dir: Path, task_id: str, repeats: int) -> list[dict[str, Any]]:
    """把一次运行的结果转成统一试次记录列表（按 trial 序号排序）。"""
    path = results_path(native_dir)
    if path is None:
        return []
    rows: list[dict[str, Any]] = []
    for index, sim in enumerate(simulations(path)):
        trial_index = sim.get("trial")
        trial_index = index if trial_index is None else int(trial_index)
        reward = reward_of(sim)
        error = error_of(sim)
        names = tool_names(sim)
        input_tokens, output_tokens = tokens(sim)
        steps = sum(1 for message in _messages(sim) if message.get("role") == "assistant")
        tests = {"tests": 1, "passed": int(reward == 1)} if isinstance(reward, (int, float)) else {}
        rows.append({
            "trial": trial_name(task_id, trial_index),
            "reward": reward,
            "error": error,
            "steps": steps,
            "tool_calls": len(names),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "started_at": sim.get("start_time") or sim.get("timestamp"),
            "finished_at": sim.get("end_time"),
            "receipts": [],
            "tests": tests,
        })
    rows.sort(key=lambda row: row["trial"])
    return rows[:repeats] if repeats > 0 else rows


def find_simulation(native_dir: Path, task_id: str, trial: str) -> dict[str, Any] | None:
    """按试次标识找回原生 simulation。"""
    path = results_path(native_dir)
    if path is None:
        return None
    for index, sim in enumerate(simulations(path)):
        trial_index = sim.get("trial")
        trial_index = index if trial_index is None else int(trial_index)
        if trial_name(task_id, trial_index) == trial:
            return sim
    return None


def summary_of(sim: dict[str, Any]) -> dict[str, Any]:
    """计算一个试次的工具调用统计（call_count / tools / last_tools）。"""
    names = [name if isinstance(name, str) and name else "other" for name in tool_names(sim)]
    return {
        "call_count": len(names),
        "tools": dict(Counter(names).most_common(20)),
        "last_tools": names[-24:],
    }
