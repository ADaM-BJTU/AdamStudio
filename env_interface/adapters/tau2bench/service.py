"""τ²-Bench BranchBench-20（tau2bench）的题包与分支服务：读取 20 道题，按参数生成分支、离线验收并提交原生运行。

上游：EditKit 1.0 的 τ²-Bench 部分（kit/envkit.py + kit/cases/tau2/*.json）与随包 tau2 运行库（upstream/src、upstream/data，提交 f8de30c）。
下游：core.branch_service、core.runs、worker.py 与 probe.py。

目录位置（benchmarks/tau2bench/ 下）：
    config.json                     评测配置：钉住的上游提交、模型角色与预算默认值（通道本身在 envscaler/shared/llm.yaml）
    kit/                            envkit.py、catalog.json（20 条 tau2 记录）与 20 个案例 JSON（评测端专用，含固定前缀与任务）
    upstream/                       tau2 源码、telecom/retail 数据与 requirements-tested.txt（不进 Git）
    .venv-tau2/                     评测自己的 Python 3.13 环境（不进 Git）
    task-packages/tasks/<题号>/     20 道题包：manifest.json 与 instruction.md
    output/branches/<branch_id>/    物化出来的分支：instruction.md、prepared.json、branch.json、acceptance.json
    output/runs/<run_id>/           运行记录 run.json、冻结的 plan.json 与原生试次 native/results.json
"""
from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from ...core import layout
from ...core.branch_service import BranchService
from ...core.runs import create_run, finish, locate, submit
from ...core.task_package import TaskPackage
from ...protocol import InterfaceError
from ...spec.runs import LABELS, BudgetPolicy, ModelProfile, RunProfile, resolve_budget
from tools.model_channels import channel_for
from tools.records import identifier, read_json, write_json

BENCH_DIR = Path(__file__).resolve().parents[3] / "benchmarks" / "tau2bench"
KIT_DIR = BENCH_DIR / "kit"
UPSTREAM_DIR = BENCH_DIR / "upstream"
#: 评测自己的 Python 3.13 虚拟环境（装 upstream/requirements-tested.txt 后可用）。
TAU2_PYTHON = BENCH_DIR / ".venv-tau2" / "bin" / "python"
#: 运行声明里的框架标识：tau2 自带 Agent 循环与用户模拟器，不由 harnesses/ 下的框架驱动。
HARNESS = "tau2"
HARNESS_LABEL = "τ-bench 2 原生运行器"
SUPPORTED_VARIANTS = ("control", "branch", "address_first")


def kit():
    """按文件路径加载 kit/envkit.py；ROOT 即 kit 目录，catalog 与 cases 都在那里。"""
    spec = spec_from_file_location("tau2bench_kit_envkit", KIT_DIR / "envkit.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 envkit：{KIT_DIR / 'envkit.py'}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def config() -> dict[str, Any]:
    """读取评测自己的 config.json（模型、预算默认值与钉住的上游信息）。"""
    return read_json(BENCH_DIR / "config.json")


def models() -> tuple[dict[str, Any], dict[str, Any]]:
    """返回 (被测 Agent 模型配置, 用户模拟器模型配置)。

    config.json 的两个模型块各写一个角色，例：{"role": "workbuddy_solver"}；
    通道、接口地址、凭据的环境变量名和代理都取自 envscaler/shared/llm.yaml 里这个角色当前的通道，
    所以接口地址只在 llm.yaml 里，评测配置和源码里都没有；换通道只改 llm.yaml 或 TEST_SOLVER 这类环境变量（选通道的规则见 tools/model_channels.py）。
    返回的字典是 worker 要的形状：{"id", "label", "litellm_model", "api_base", "api_key_env", "proxy_url", "args"}。
    """
    cfg = config()
    return _model(cfg["agent_model"], cfg.get("model_args")), _model(cfg["user_model"], cfg.get("model_args"))


def _model(block: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """模型块 → worker 要的模型配置。

    例：角色 workbuddy_solver 当前的通道 provider 是 openai、model 是 <模型名> 时，返回的 litellm_model 是 "openai/<模型名>"。
    """
    name, channel, key_env = channel_for(block["role"])
    return {
        "id": name, "label": channel.get("label") or name,
        "litellm_model": f"{channel.get('provider', 'openai')}/{channel['model']}",
        "api_base": channel["base_url"], "api_key_env": key_env, "proxy_url": channel.get("proxy_url") or "",
        "args": dict(args or {}),
    }


def run_profile() -> RunProfile:
    """声明 tau2bench 的运行方式：唯一标识 HARNESS，模型是 config.json 的模型角色在 llm.yaml 里的当前通道，单题默认 900 秒。

    预算默认值与重复、并发上限全部来自 benchmarks/tau2bench/config.json。
    """
    cfg = config()
    agent, user = models()
    budget = cfg["budget"]
    low, high = budget["timeout_limits"]
    policy = BudgetPolicy(
        defaults={"timeout_sec": int(budget["default_timeout_sec"])},
        sources={"timeout_sec": "评测配置"},
        limits={"timeout_sec": (int(low), int(high))},
        efforts=[],
    )
    credentials = list(dict.fromkeys([agent["api_key_env"], user["api_key_env"]]))
    return RunProfile(
        harness=HARNESS,
        label=HARNESS_LABEL,
        models=[ModelProfile(id=agent["id"], label=agent.get("label", ""), credentials=credentials, budget=policy)],
        accepts=("harness", "model", "repeats"),
        scopes=("branch",),
        max_repeats=int(budget["max_repeats"]),
        max_concurrency=int(budget["max_concurrency"]),
    )


class Tau2Task(TaskPackage):
    """一道 BranchBench-20 题：一个编辑维度 + 一个 seed 维度，预设 control / branch（C 组另有 address_first）。"""

    def __init__(self, directory: str | Path):
        """绑定题包目录 task-packages/tasks/<题号>/，读入清单、题面与该题案例。"""
        self.package_dir = Path(directory)
        manifest = read_json(self.package_dir / "manifest.json")
        super().__init__(manifest, self.package_dir)
        self.instruction_text = (self.package_dir / "instruction.md").read_text(encoding="utf-8")
        self.case = kit().describe(self.spec.id)

    def prepare_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """按参数生成评测端封套；seed 单独传给 envkit.prepare，其余维度作为 parameters 映射到预设。"""
        normalized = self.normalize(params)
        seed = int(normalized.pop("seed"))
        return kit().prepare(self.spec.id, seed=seed, parameters=normalized)

    def instruction(self, params: dict[str, Any]) -> str:
        """返回题面摘要；编辑维度与 seed 不改变这份给评测者看的摘要。"""
        return self.instruction_text

    def generate(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """在分支目录写出 instruction.md 与 prepared.json，返回写进 branch.json 的 facts。"""
        prepared = self.prepare_params(params)
        (directory / "instruction.md").write_text(self.instruction_text, encoding="utf-8")
        write_json(directory / "prepared.json", prepared)
        runtime = prepared["runtime"]
        return {
            "format": "tau2-branchbench",
            "case_id": self.spec.id,
            "variant": prepared["variant"],
            "seed": prepared["seed"],
            "domain": runtime["domain"],
            "max_steps": runtime["max_steps"],
            "replay_steps": runtime["replay_steps"],
        }

    def check_files(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """纯标准库校验分支内容与参数一致：题面、prepared.json、任务与评分条件、控制器/前缀与步数。"""
        checks: dict[str, bool] = {}
        try:
            prepared = self.prepare_params(params)
        except ValueError as exc:
            return {"ok": False, "checks": {"params": False}, "reason": str(exc)}
        checks["params"] = True
        variant = prepared["variant"]
        checks["variant_supported"] = variant in SUPPORTED_VARIANTS
        path = directory / "instruction.md"
        checks["instruction"] = path.is_file() and path.read_text(encoding="utf-8") == self.instruction_text
        prepared_path = directory / "prepared.json"
        checks["prepared"] = prepared_path.is_file() and read_json(prepared_path) == prepared
        runtime = prepared["runtime"]
        task = runtime["task"]
        checks["domain"] = runtime["domain"] == self.manifest.get("domain")
        checks["seed"] = int(prepared["seed"]) in [int(seed) for seed in self.case["seeds"]]
        checks["evaluation_criteria"] = task.get("evaluation_criteria") == self.case["original"].get("evaluation_criteria")
        checks["user_scenario"] = task.get("user_scenario") == self.case["original"].get("user_scenario")
        max_steps = int(runtime["max_steps"])
        checks["budget"] = max_steps == int(self.case["budget"]["limit"]) and max_steps > int(runtime.get("replay_steps", 0))
        prefix = runtime.get("forced_history") or []
        checks["replay_steps"] = int(runtime.get("replay_steps", 0)) == max(0, len(prefix) - 1)
        policy = (runtime.get("user_controller") or {}).get("policy")
        checks["controller"] = policy in ("state", "location", "staged", "boundary", "relapse")
        family = (self.case.get("runtime_inputs") or {}).get("family")
        expected_policy = "state" if family == "state" else "location" if family == "location" else "staged" if family == "staged" else "boundary" if family == "boundary" else "relapse"
        checks["controller_family"] = policy == expected_policy
        if family == "state":
            control = self.prepare_params({**self.spec.defaults})
            base_actions = control["runtime"]["task"]["initial_state"]["initialization_actions"]
            branch_actions = task["initial_state"]["initialization_actions"]
            if variant == "control":
                checks["initialization_actions"] = branch_actions == base_actions
            else:
                checks["initialization_actions"] = len(branch_actions) > len(base_actions) and branch_actions[:len(base_actions)] == base_actions
        ok = all(checks.values())
        reason = None if ok else "分支结构与参数不一致：" + ", ".join(name for name, value in checks.items() if not value)
        return {"ok": ok, "variant": variant, "checks": checks, **({"reason": reason} if reason else {})}

    def acceptance(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """离线验收分支：结构校验后在评测自己的虚拟环境里装配模拟世界并回放到接手点（不调用模型）。"""
        report = self.check_files(directory, params)
        result: dict[str, Any] = {
            "passed": False,
            "method": "tau2branch-offline-handoff",
            "case_id": self.spec.id,
            "variant": report.get("variant"),
            "checks": report.get("checks", {}),
        }
        if not report["ok"]:
            result["reason"] = report.get("reason")
            return result
        if not TAU2_PYTHON.is_file():
            result["reason"] = f"未安装 tau2 运行环境：{TAU2_PYTHON}"
            return result
        command = [str(TAU2_PYTHON), "-B", "-m", "env_interface.adapters.tau2bench.probe", str(directory)]
        try:
            process = subprocess.run(command, cwd=BENCH_DIR.parents[1], capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            result["reason"] = f"探针未能运行：{type(exc).__name__}"
            return result
        if process.returncode != 0:
            lines = [line.strip() for line in (process.stderr or process.stdout).splitlines() if line.strip()]
            result["reason"] = (lines[-1] if lines else "") or f"探针退出码 {process.returncode}"
            return result
        try:
            probe = json.loads(process.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            result["reason"] = "探针输出不是 JSON"
            return result
        result["probe"] = probe
        result["passed"] = bool(probe.get("passed"))
        if not result["passed"]:
            result["reason"] = probe.get("reason") or "探针未通过"
        return result


class Tau2BenchService(BranchService):
    """tau2bench 的任务清单、分支目录、验收与运行提交。"""

    def __init__(self, repo_root: str | Path):
        """定位题包目录、分支目录与运行记录目录。"""
        self.repo_root = Path(repo_root)
        self.bench_dir = BENCH_DIR
        self.tasks_dir = self.bench_dir / "task-packages" / "tasks"
        self.runs = layout.runs_dir(self.repo_root, "tau2bench")
        branches = layout.branches_dir(self.repo_root, "tau2bench")
        super().__init__(branches)

    def packages(self) -> list[dict[str, Any]]:
        """按题号顺序返回 20 道题包清单（TAU-A01…TAU-D05）。"""
        rows = [read_json(path) for path in self.tasks_dir.glob("*/manifest.json")]
        return sorted(rows, key=lambda row: row["id"])

    def describe(self, task_id: str) -> dict[str, Any]:
        """读取一道题的 manifest.json；不存在时抛 FileNotFoundError。"""
        return read_json(self.tasks_dir / identifier(task_id) / "manifest.json")

    def package(self, task_id: str) -> Tau2Task:
        """按题号加载题包；题号不合法或题包不存在时抛 ValueError / InterfaceError。"""
        tid = identifier(task_id)
        directory = self.tasks_dir / tid
        if not (directory / "manifest.json").is_file():
            raise InterfaceError(f"tau2bench 任务包不存在：{tid}")
        return Tau2Task(directory)

    def run(self, branch_id: str, config_in: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交一次分支评测；dry_run 只写 planned 记录并返回将要执行的命令。

        config 接受 harness、model、repeats、timeout_sec 与 dry_run；其余键、越界重复次数或时限都会抛异常。
        """
        branch = self.get_branch(branch_id)
        supplied = dict(config_in or {})
        if "dry_run" in supplied and type(supplied["dry_run"]) is not bool:
            raise ValueError("dry_run 应为布尔值")
        dry_run = bool(supplied.pop("dry_run", False))
        profile = run_profile()
        model = profile.model(supplied.get("model") or profile.models[0].id)
        harness = supplied.get("harness") or profile.harness
        if harness != profile.harness:
            raise ValueError(f"tau2bench 不支持执行框架 {harness}")
        repeats = supplied.get("repeats", 1)
        if type(repeats) is not int or not 1 <= repeats <= (profile.max_repeats or 1):
            raise ValueError(f"重复次数应为 1 至 {profile.max_repeats} 之间的整数")
        manifest = self.describe(branch["task_id"])
        overrides = {key: value for key, value in supplied.items() if key in LABELS}
        unknown = set(supplied) - {"harness", "model", "repeats"} - set(LABELS)
        if unknown:
            raise ValueError("未知运行参数：" + ", ".join(sorted(unknown)))
        resolved = resolve_budget(model.budget, manifest, overrides)
        effective = {"harness": profile.harness, "model": model.id, "repeats": repeats, **resolved["values"]}
        credential = model.credentials[0] if model.credentials else None
        if not dry_run and credential and not os.environ.get(credential):
            raise InterfaceError(f"缺少模型凭据环境变量：{credential}")
        task = self.package(branch["task_id"])
        report = task.check_files(self.branches_dir / identifier(branch_id), branch["params"])
        if not report["ok"]:
            raise ValueError(f"分支未通过 tau2bench 校验：{report.get('reason')}")
        directory, record = create_run(
            self.runs,
            branch_id,
            effective,
            benchmark="tau2bench",
            task_id=branch["task_id"],
            domain=manifest["domain"],
            source_id=manifest.get("source_id", ""),
            params=branch.get("params", {}),
            experiment=branch.get("experiment", {}),
            harness=profile.harness,
            results=[],
        )
        plan = read_json(self.branches_dir / identifier(branch_id) / "prepared.json")
        write_json(directory / "plan.json", plan)
        worker = [str(TAU2_PYTHON), "-B", "-m", "env_interface.adapters.tau2bench.worker", str(directory)]
        if dry_run:
            return finish(directory, record, "planned", command=worker)
        if not TAU2_PYTHON.is_file():
            finish(directory, record, "error", error=f"未找到 tau2 运行环境：{TAU2_PYTHON}")
            raise InterfaceError(f"未找到 tau2 运行环境：{TAU2_PYTHON}")
        return submit(directory, record, worker, self.repo_root)

    def branches(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出已有分支摘要；给 task_id 时只扫该题前缀的分支目录。"""
        if task_id:
            paths = sorted(self.branches_dir.glob(f"{identifier(task_id)}-*/branch.json"), reverse=True)
        else:
            paths = sorted(self.branches_dir.glob("*/branch.json"), reverse=True)
        items: list[dict[str, Any]] = []
        for path in paths:
            data = read_json(path)
            if data.get("task_id") not in {row["id"] for row in self.packages()}:
                continue
            acc = path.parent / "acceptance.json"
            items.append({
                "branch_id": data["branch_id"],
                "task_id": data["task_id"],
                "params": data.get("params", {}),
                "changes": data.get("changes", {}),
                "accepted": read_json(acc).get("passed") if acc.is_file() else None,
                "created_at": data.get("created_at", ""),
                "path": data.get("path", str(path.parent)),
            })
        return items

    def get_run(self, run_id: str) -> dict[str, Any]:
        """按 run_id 读取 run.json；记录不存在时抛 FileNotFoundError。"""
        directory = locate([self.runs], run_id)
        return read_json(directory / "run.json")
