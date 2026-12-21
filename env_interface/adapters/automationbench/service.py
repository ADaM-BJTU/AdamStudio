"""AutomationBench 的题包与分支服务：读取 30 道公开题，按参数生成分支、离线验收并提交原生运行。

上游是 adapter.py（统一接口的请求转到这里）；下游是 core.branch_service、core.runs、worker.py 与 benchmarks/automationbench 下的题库与运行环境。

目录位置（benchmarks/automationbench/ 下）：
    config.json                     评测配置：钉住的上游提交、预算上限与离线运行说明
    kit/                            EditKit 1.0 的 envkit.py、catalog.json 与 30 个案例 JSON（含隐藏状态、断言、探针请求，评测端专用）
    upstream/                       Zapier 的 automationbench 1.5.0.1 源码（不进 Git）
    task-packages/tasks/<题号>/     30 个题包：manifest.json 与 instruction.md
    output/branches/<branch_id>/    物化出来的分支：instruction.md、prepared.json、branch.json、acceptance.json
    output/runs/<run_id>/           运行记录 run.json、冻结的 plan.json 与原生试次 native/<题号>__trial0/
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from ...core import layout
from ...core.branch_service import BranchService
from ...core.runs import create_run, finish, locate, submit
from ...core.solver import project_solver
from ...core.task_package import TaskPackage
from ...protocol import InterfaceError
from ...spec.runs import RunProfile, native_profile
from tools.records import identifier, read_json, write_json

#: <项目根>/benchmarks/automationbench，由本文件位置推出（service.py 在 env_interface/adapters/automationbench/ 下）。
BENCH_DIR = Path(__file__).resolve().parents[3] / "benchmarks" / "automationbench"
#: EditKit 的案例与元数据（envkit.py 要求它所在目录有 catalog.json 与 cases/）。
KIT_DIR = BENCH_DIR / "kit"
#: 上游 automationbench 源码（不进 Git）。
UPSTREAM_DIR = BENCH_DIR / "upstream"
#: 评测自己的 Python 环境：装好上游依赖后才有 verifiers / datasets（不进 Git）。
AB_PYTHON = BENCH_DIR / ".venv-ab" / "bin" / "python"
#: 运行声明里的框架标识：原生执行框架（沿用评测自己的作业模板，模型取项目配置）。
HARNESS = "native"


def kit():
    """按文件路径加载 kit/envkit.py；envkit 的 ROOT 取它自己的目录，catalog 与 cases 都在那里。"""
    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("automationbench_kit_envkit", KIT_DIR / "envkit.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 envkit：{KIT_DIR / 'envkit.py'}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def config() -> dict[str, Any]:
    """读取评测自己的 config.json（钉住的上游版本与运行预算说明）。"""
    return read_json(BENCH_DIR / "config.json")


def instruction_text(case: dict[str, Any]) -> str:
    """把案例原题的 prompt 消息列表写成给人看的题面（system 与 user 各一段）。"""
    parts = []
    for message in case["original"]["prompt"]:
        role = message.get("role", "user")
        content = message.get("content", "")
        if isinstance(content, list):
            content = "\n".join(str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content)
        parts.append(f"[{role}]\n\n{content}".rstrip())
    return "\n\n".join(parts) + "\n"


class AutomationBenchTask(TaskPackage):
    """一道 AutomationBench 公开题：三个维度（两处初始状态 + 一处回执拦截），四个预设（control/S/T/I）。

    原题 JSON 在 kit/cases/automationbench/<题号>.json，经 envkit.describe 校验 SHA-256 后读入。
    分支里写两份运行时需要的文件：
    - instruction.md：渲染后的题面（所有预设共享同一段题面，预设只改初始状态或 API 回执）；
    - prepared.json：envkit.prepare 为这组参数生成的评测端封套（修改后的 task、hook、max_turns、probe_requests）。
    """

    def __init__(self, directory: str | Path):
        """绑定题包目录 task-packages/tasks/<题号>/，读入清单、题面与该题的案例。"""
        self.package_dir = Path(directory)
        manifest = read_json(self.package_dir / "manifest.json")
        super().__init__(manifest, self.package_dir)
        self.case = kit().describe(self.spec.id)

    def prepare_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """按参数生成评测端封套；参数不合法、多项编辑叠加或不是登记预设时抛 ValueError。"""
        return kit().prepare(self.spec.id, parameters=dict(params))

    def instruction(self, params: dict[str, Any]) -> str:
        """返回题面正文；S/T/I 只改运行条件不改题面，所以与各参数无关。"""
        return instruction_text(self.case)

    def generate(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """在分支目录写出 instruction.md 与 prepared.json，返回写进 branch.json 的 facts。"""
        prepared = self.prepare_params(params)
        (directory / "instruction.md").write_text(self.instruction(params), encoding="utf-8")
        write_json(directory / "prepared.json", prepared)
        runtime = prepared["runtime"]
        return {
            "format": "automationbench-case",
            "case_id": self.spec.id,
            "variant": prepared["variant"],
            "max_turns": runtime["max_turns"],
            "hook": (runtime.get("hook") or {}).get("kind"),
        }

    def check_files(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """纯标准库校验分支内容与参数一致：题面、prepared.json、状态编辑摘要、回执拦截配置。

        返回 {'ok': 布尔, 'variant': ..., 'checks': {各项: 布尔}, 'reason': 可选说明}。
        例：S 预设的分支把状态 patch 应用后与案例记录的 result_state_sha256 一致；I 预设的分支带 hook 且 probe_requests 非空。
        """
        checks: dict[str, bool] = {}
        reason = None
        try:
            prepared = self.prepare_params(params)
        except ValueError as exc:
            return {"ok": False, "checks": {"params": False}, "reason": str(exc)}
        checks["params"] = True
        variant = prepared["variant"]
        checks["variant_supported"] = variant in ("control", "S", "T", "I")
        instruction_path = directory / "instruction.md"
        checks["instruction"] = instruction_path.is_file() and instruction_path.read_text(encoding="utf-8") == self.instruction(params)
        prepared_path = directory / "prepared.json"
        checks["prepared"] = prepared_path.is_file() and read_json(prepared_path) == prepared
        runtime = prepared["runtime"]
        checks["prompt_and_tools"] = bool(runtime["task"].get("prompt")) and runtime.get("toolset") == "api"
        variant_record = self.case["variants"].get(variant) or {}
        expected_sha = variant_record.get("result_state_sha256")
        if expected_sha:
            state = runtime["task"]["info"]["initial_state"]
            actual = hashlib.sha256(json.dumps(state, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            checks["state_sha256"] = actual == expected_sha
        if variant == "I":
            hook = runtime.get("hook") or {}
            expected_hook = variant_record.get("hook") or {}
            checks["hook"] = bool(hook) and hook.get("rule_id") == expected_hook.get("rule_id") and hook.get("kind") == expected_hook.get("kind")
            checks["probe_requests"] = bool(runtime.get("probe_requests"))
        ok = all(checks.values())
        if not ok:
            bad = ", ".join(name for name, value in checks.items() if not value)
            reason = f"分支结构与参数不一致：{bad}"
        return {"ok": ok, "variant": variant, "checks": checks, **({"reason": reason} if reason else {})}

    def acceptance(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """离线验收分支：先做结构校验，再在评测自己的虚拟环境里起一次模拟世界跑探针。

        探针不调用模型：初始化世界、检查题面与工具非空、调用 grade()；I 预设还会执行案例登记的 probe_requests 并确认触发了事件。
        运行环境未安装、探针退出非零或结果不是 passed 时返回 passed=False 与原因。
        """
        report = self.check_files(directory, params)
        result: dict[str, Any] = {
            "passed": False,
            "method": "automationbench-offline-probe",
            "case_id": self.spec.id,
            "variant": report.get("variant"),
            "checks": report.get("checks", {}),
        }
        if not report["ok"]:
            result["reason"] = report.get("reason")
            return result
        if not AB_PYTHON.is_file():
            result["reason"] = f"未安装 AutomationBench 运行环境：{AB_PYTHON}"
            return result
        command = [str(AB_PYTHON), "-B", "-m", "env_interface.adapters.automationbench.probe", str(directory)]
        try:
            process = subprocess.run(command, cwd=BENCH_DIR.parents[1], capture_output=True, text=True, timeout=180)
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


class AutomationBenchService(BranchService):
    """AutomationBench 的任务清单、分支目录、验收与运行提交。"""

    def __init__(self, repo_root: str | Path):
        """定位题包目录、分支目录与运行记录目录。"""
        self.repo_root = Path(repo_root)
        self.bench_dir = BENCH_DIR
        self.tasks_dir = self.bench_dir / "task-packages" / "tasks"
        self.runs = layout.runs_dir(self.repo_root, "automationbench")
        branches = layout.branches_dir(self.repo_root, "automationbench")
        super().__init__(branches)

    def _sort_key(self, task_id: str) -> tuple[str, int]:
        prefix, _, number = task_id.partition("-")
        return (prefix, int(number) if number.isdigit() else 0)

    def packages(self) -> list[dict[str, Any]]:
        """按 AB-01…AB-30 顺序返回全部题包清单。"""
        rows = [read_json(path) for path in self.tasks_dir.glob("*/manifest.json")]
        return sorted(rows, key=lambda row: self._sort_key(row["id"]))

    def describe(self, task_id: str) -> dict[str, Any]:
        """读取一道题的 manifest.json；不存在时抛 FileNotFoundError。"""
        return read_json(self.tasks_dir / identifier(task_id) / "manifest.json")

    def package(self, task_id: str) -> AutomationBenchTask:
        """按题号加载题包；题号不合法或题包不存在时抛 ValueError / InterfaceError。"""
        tid = identifier(task_id)
        directory = self.tasks_dir / tid
        if not (directory / "manifest.json").is_file():
            raise InterfaceError(f"automationbench 任务包不存在：{tid}")
        return AutomationBenchTask(directory)

    def profile(self) -> tuple[dict[str, Any], str]:
        """项目默认求解模型（llm.yaml 的 workbuddy_solver）与保存凭据的环境变量名；不在评测配置里写死模型。"""
        return project_solver(self.repo_root)

    def run(self, branch_id: str, config_in: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交一次分支评测；config 只接受 None、{} 或 {'dry_run': 布尔值}。

        dry_run 只写 planned 记录并返回将要执行的命令；正式提交前要求项目模型凭据环境变量已设置。
        分支必须通过结构校验（题面、prepared.json、状态摘要、hook 与参数一致），否则抛 ValueError。
        """
        if config_in not in (None, {}, {"dry_run": False}, {"dry_run": True}):
            raise ValueError("AutomationBench 只支持项目默认模型与 dry_run")
        dry_run = bool((config_in or {}).get("dry_run"))
        branch = self.get_branch(branch_id)
        directory_branch = self.branches_dir / identifier(branch_id)
        task = self.package(branch["task_id"])
        report = task.check_files(directory_branch, branch["params"])
        if not report["ok"]:
            raise ValueError(f"分支未通过 AutomationBench 校验：{report.get('reason')}")
        settings, credential = self.profile()
        if not dry_run and not os.environ.get(credential):
            raise InterfaceError(f"缺少模型凭据环境变量：{credential}")
        plan = read_json(directory_branch / "prepared.json")
        manifest = self.describe(branch["task_id"])
        effective = {
            "harness": HARNESS,
            "model": settings["WB_SOLVER_MODEL_ID"],
            "repeats": 1,
            "max_turns": int(plan["runtime"]["max_turns"]),
        }
        directory, record = create_run(
            self.runs,
            branch_id,
            {**effective, **({"dry_run": True} if dry_run else {})},
            benchmark="automationbench",
            task_id=branch["task_id"],
            domain=manifest.get("domain", ""),
            params=branch.get("params", {}),
            experiment=branch.get("experiment", {}),
            harness=HARNESS,
            results=[],
        )
        write_json(directory / "plan.json", plan)
        worker = [str(AB_PYTHON), "-B", "-m", "env_interface.adapters.automationbench.worker", str(directory)]
        if dry_run:
            return finish(directory, record, "planned", command=worker)
        if not AB_PYTHON.is_file():
            finish(directory, record, "error", error=f"未找到 AutomationBench 运行环境：{AB_PYTHON}")
            raise InterfaceError(f"未找到 AutomationBench 运行环境：{AB_PYTHON}")
        return submit(directory, record, worker, self.repo_root)

    def get_run(self, run_id: str) -> dict[str, Any]:
        """按 run_id 读取 run.json；记录不存在时抛 FileNotFoundError。"""
        directory = locate([self.runs], run_id)
        return read_json(directory / "run.json")
