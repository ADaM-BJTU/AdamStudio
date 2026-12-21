"""SWE-bench Pro v2 的任务基类与分支服务：题面渲染、分支生成、容器内验收与评测提交。

上游是 adapter.py（把统一接口的请求转到这里）和各题包的 task.py；下游是 core.branch_service（分支的原子构建与验收落盘）、core.runs（运行记录）、
评测自己的入口 run.sh（接收原生 Harbor 参数）、统一入口的 swepro.configure（生成运行用的 Harbor 作业配置）和 results.py（读 Harbor 写出的试次）。

涉及的目录都在 benchmarks/swe-bench-pro-v2/ 下：

    datasets/v2/tasks/<实例名>/          上游只读原题：task.toml、instruction.md、tests/、solution/、environment/
    task-packages/tasks/<题号>/          题包源码：manifest.json、task.py、acceptance.json，以及题面片段、补丁样本和 contract 覆盖文件
    task-packages/branches/<分支>/       物化出来的分支
    output/runs/<run_id>/                运行记录 run.json；原生输出在 generate/（模型解题）与 native/（官方 verifier 复评）
    output/runs/acceptance-<编号>/       验收的原生输出，每个分支一个子目录

题号用短名（例：qutebrowser-c09e143），原题的完整实例名记在清单的 runtime.instance_id 里：
实例名有 141 个字符，超过统一接口标识符 121 个字符的上限，不能直接当题号。

分支是一个可以直接交给 Harbor 的任务目录。以 dehint 档位为例：

    branches/qutebrowser-c09e143-dehint/
    ├── branch.json              参数、题面、相对原题的改动、可比性
    ├── acceptance.json          验收之后才有
    ├── task.toml                [task] name 里的实例名换成题号（swebench-pro/<题号>），其余同原题
    ├── instruction.md           按参数渲染的题面
    ├── tests/                   官方验证脚本原样复制；contract 档位下换上新的 test_patch.patch 与 config.json
    ├── solution/                参考解；contract 档位下换上新的 gold_patch.diff
    └── environment/Dockerfile

Harbor 把试次的 task_name 写成 task.toml 里 [task] name 的最后一段。
分支沿用题号而不是分支号（Terminal-Bench 的分支也沿用原题的任务名）：core.traces 按题号的前 32 个字符找试次目录，再按 task_name 认题，
所以各分支跑出的试次都归在这道题的题号下，分支号取自运行记录里的 branch_id；试次目录名仍以分支号开头，因为 Harbor 取的是任务目录名。

原题题面是固定的一段外壳加 PR 描述，PR 描述里有两节小标题：

    A code repository is available in the `/app` directory. Your task is to implement the changes necessary to satisfy the following Pull Request (PR) description:
    <pr_description>
    …
    ## Requirements
    …
    ## New Interfaces
    No new interfaces are introduced.
    </pr_description>
    Constraints: …

题面的改动都用题包里的片段文件表达，DefaultTask.instruction() 把它们拼进这个外壳：
- discussion：插在 Requirements 之前的一段讨论；
- requirements：整节替换 Requirements；
- additional：插在 Requirements 与 New Interfaces 之间的 Additional Requirements。
"""
from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from ...core import layout
from ...core.branch_service import BranchService
from ...core.runs import create_run, finish, locate, submit
from ...core.task_package import TaskPackage
from ...protocol import InterfaceError
from . import results as native_results
from tools.records import identifier, new_id, read_json, write_json

#: 本评测的标识，也是它生成物目录 benchmarks/<标识>/output/ 的名字。
BENCHMARK = "swe-bench-pro-v2"
#: <项目根>/benchmarks/<标识>，由本文件的位置推出（service.py 在 env_interface/adapters/swebench_pro/ 下）。
BENCH_DIR = Path(__file__).resolve().parents[3] / "benchmarks" / BENCHMARK
#: 项目根。
REPO_ROOT = BENCH_DIR.parents[1]
#: 评测自己的入口：接收原生 Harbor 参数，负责 Docker 环境、Harbor 解释器和模型环境。
ENTRY = BENCH_DIR / "run.sh"
#: 被测 Agent 的默认执行器键，沿用两轮基线跑题时用的那一个；模型、预算和凭据的变量名由统一入口按各执行器的声明取，换执行器见 agent()。
SOLVER_AGENT = "deepseek"

REQUIREMENTS = "## Requirements"
NEW_INTERFACES = "\n## New Interfaces"


def runs_root() -> Path:
    """新运行和验收的输出统一写在这里：<项目根>/benchmarks/<标识>/output/runs，由 core.layout.runs_dir 给出。"""
    return layout.runs_dir(REPO_ROOT, BENCHMARK)


def concurrency() -> int:
    """验收时一个 Harbor 作业里同时跑几个试次，取自环境变量 SWEBENCH_PRO_CONCURRENCY，缺省 4。

    每个试次是一个上限 1 CPU、4 GB 内存的题目容器，验收只跑官方 verifier，不调用模型。
    例：设了 SWEBENCH_PRO_CONCURRENCY=6 时，参考解的 5 次试次同时启动。
    """
    return int(os.environ.get("SWEBENCH_PRO_CONCURRENCY", "4"))


def use_baseline() -> None:
    """把项目根的 src/ 放进模块搜索路径：统一入口（baseline 包）没有安装，按顶层包名导入前要先能找到它。"""
    if str(REPO_ROOT / "src") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "src"))


def agent() -> str:
    """这次运行用哪个执行器跑被测 Agent：环境变量 SWEBENCH_PRO_AGENT 指定了就用它，否则是 SOLVER_AGENT。

    取值是统一入口认识的执行器键（例：deepseek、codex、opencode），模型和预算由统一入口按键取各自的声明。
    例：设了 SWEBENCH_PRO_AGENT=codex 时返回 codex，模型取统一入口给 Codex 选定的那一个，run_profiles() 的展示名随之变化。
    """
    return os.environ.get("SWEBENCH_PRO_AGENT", "").strip() or SOLVER_AGENT


def solver() -> dict[str, Any]:
    """求解模型通道：经统一入口的 swepro.model_config 取当前执行器（见 agent()）用的那一项。

    返回通道的参数（model、reasoning_effort、max_tokens、context_window）和保存凭据的环境变量名 api_key_env；凭据的值不在这里。
    例：当前项目配置下 deepseek 执行器返回的 model 是 deepseek-v4.1-flash-workbuddy，api_key_env 是一个环境变量的名字。
    """
    use_baseline()
    from baseline.core import Suite
    from baseline.swepro import model_config

    return model_config(Suite(REPO_ROOT), agent())


def retitle(toml_text: str, name: str) -> str:
    """把 task.toml 里 [task] 段的 name 换成 name。

    文件里第一处顶格的 name = "…" 就是它；[metadata] 里作者的 name 键写作 author_name，不会撞上。
    例：原题是 name = "swebench-pro/instance_qutebrowser__…"，传 "swebench-pro/qutebrowser-c09e143" 后只换这一行的引号里的内容。
    """
    return re.sub(r'(?m)^name = "[^"\n]*"$', f'name = "{name}"', toml_text, count=1)


class SWEBenchProTask(TaskPackage):
    """一道题的任务基类：原题目录整体复制成分支，再按参数换题面和覆盖文件。

    题包的 task.py 继承它并覆写两个方法：fragments() 说这组参数用哪些题面片段，overlays() 说用题包里的哪些文件覆盖原题的哪些文件。
    """

    def __init__(self, directory: str | Path, source: str | Path):
        """绑定题包目录（含 manifest.json、task.py、acceptance.json）与上游只读原题目录。

        directory 下的 manifest.json 读入后交给 TaskPackage 校验成 TaskSpec。
        例：SWEBenchProService.package('qutebrowser-c09e143-dehint'.replace('-dehint', '')) 传入的是
          task-packages/tasks/qutebrowser-c09e143 与 datasets/v2/tasks/instance_qutebrowser__qutebrowser-c09e1439…。
        """
        self.package_dir = Path(directory)
        super().__init__(read_json(self.package_dir / "manifest.json"), source)

    def fragment(self, name: str) -> str:
        """读题包里的一个题面片段文件（相对题包目录的路径），行尾统一成换行。"""
        return (self.package_dir / name).read_text(encoding="utf-8").replace("\r\n", "\n")

    def fragments(self, params: dict[str, Any]) -> dict[str, str | None]:
        """这组参数用到的题面片段：{requirements, additional, discussion}，值是题包内的路径，不用的是 None。

        基类什么都不换；题包的 task.py 按参数覆写。
        """
        return {}

    def overlays(self, params: dict[str, Any]) -> dict[str, str]:
        """这组参数要用题包里的哪些文件覆盖原题的哪些文件：{题包内的路径: 分支里的路径}。

        基类什么都不覆盖；题包的 task.py 按参数覆写。
        例：qutebrowser 的 contract 档位返回
          {'contract/tests/test_patch.patch': 'tests/test_patch.patch', 'contract/tests/config.json': 'tests/config.json',
           'contract/solution/gold_patch.diff': 'solution/gold_patch.diff'}。
        """
        return {}

    def instruction(self, params: dict[str, Any]) -> str:
        """按参数渲染题面：原题题面的外壳不动，PR 描述里的 Requirements 一节按片段替换，讨论和附加要求插在各自的位置。

        三个片段都不用的时候返回的就是原题题面。
        原题里找不到恰好一处 Requirements 和一处 New Interfaces 时抛 InterfaceError：上游题面的结构变了，片段的位置就对不上。
        """
        original = self.original_instruction()
        if original.count(REQUIREMENTS) != 1 or original.count(NEW_INTERFACES) != 1:
            raise InterfaceError(f"原题题面的结构与预期不符：{self.spec.id}")
        head, rest = original.split(REQUIREMENTS, 1)
        body, tail = rest.split(NEW_INTERFACES, 1)
        parts = self.fragments(params)
        text = head
        if parts.get("discussion"):
            text += self.fragment(parts["discussion"]) + "\n"
        text += self.fragment(parts["requirements"]) if parts.get("requirements") else REQUIREMENTS + body
        if parts.get("additional"):
            text += "\n" + self.fragment(parts["additional"])
        return text + NEW_INTERFACES + tail

    def generate(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """把原题目录整体复制进分支目录，换上覆盖文件和题面，再把 Harbor 任务名里的实例名换成题号。

        任务名写成 <原命名空间>/<题号>（例：swebench-pro/qutebrowser-c09e143），分支沿用题号而不是分支号，原因见模块说明里的 trace_layout 一段。
        返回写进 branch.json 的 facts：instruction_chars 是题面的字符数，overlays 是换掉的分支内路径，image 是题目镜像。
        """
        shutil.copytree(self.source, directory, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        overlays = self.overlays(params)
        for packaged, target in overlays.items():
            shutil.copy2(self.package_dir / packaged, directory / target)
        instruction = self.instruction(params)
        (directory / "instruction.md").write_text(instruction, encoding="utf-8")
        task_toml = directory / "task.toml"
        original = task_toml.read_text(encoding="utf-8")
        match = re.search(r'(?m)^name = "([^"]*)"$', original)
        if match is None:
            raise InterfaceError(f"原题的 task.toml 里没有任务名：{self.spec.id}")
        namespace, _, _ = match.group(1).rpartition("/")
        task_toml.write_text(retitle(original, f"{namespace}/{self.spec.id}" if namespace else self.spec.id), encoding="utf-8")
        image = re.search(r'(?m)^docker_image = "([^"]*)"$', original)
        return {"instruction_chars": len(instruction), "overlays": sorted(overlays.values()),
                "image": image.group(1) if image else None}

    def acceptance(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """在题目镜像的新容器里跑三类试次（参考解、什么都不做、补丁回放），全部走官方 test.sh，再和题包 acceptance.json 的预期逐项核对。

        预期按验证脚本的种类取，种类记在报告的 verifier 里：清单里 verifier_dimension 这个维度取默认值时是 original（原题的测试），
        否则是这个维度的取值（例：qutebrowser 的 manual_clean_and_grouped_completion、protonmail 的 repaired）；
        每份补丁只在 when 里的维度都等于给定值、并且对这种验证脚本写了预期时才回放。
        passed 为真要同时满足：没有任何异常（试次报错、补丁没应用上、缺试次），参考解每次都得满分，什么都不做得 0 分，每份补丁的得分和挂掉的必过测试都和预期一致。

        例：qutebrowser-c09e143-contract 的验收报告里 oracle 是 {'expected': 1, 'attempts': 5, 'rewards': [1.0, 1.0, 1.0, 1.0, 1.0], 'pass^k': 1.0}，
          patches 里 round-1 那一项的 reward 是 0.0，failed_required 与 expected_failed 都是 8 项新测试。
        """
        plan = read_json(self.package_dir / "acceptance.json")
        dimension = plan["verifier_dimension"]
        default = self.spec.dimension_map[dimension].default
        verifier = "original" if params[dimension] == default else params[dimension]
        patches = [entry for entry in plan["patches"]
                   if verifier in entry["expect"]
                   and all(params.get(key) == value for key, value in (entry.get("when") or {}).items())]
        jobs = runs_root() / new_id("acceptance") / directory.name
        jobs.mkdir(parents=True)
        self._run_job(jobs, directory, "oracle", [{"name": "oracle"}], int(plan["oracle"]["attempts"]))
        replays = [self._replay_agent(jobs, directory.name, entry) for entry in patches]
        self._run_job(jobs, directory, "negatives", [{"name": "nop"}, *replays], 1)
        return self._report(jobs, directory, plan, patches, verifier)

    def _run_job(self, jobs: Path, directory: Path, name: str, agents: list[dict[str, Any]], attempts: int) -> None:
        """跑一个 Harbor 作业：题目是 directory 这一个分支，每个智能体各跑 attempts 次，输出写进 jobs/<name>/。

        作业配置写进 jobs/<name>-config.json，评测入口的输出写进 jobs/<name>.log。
        参考解要跑多次而补丁只回放一次，所以参考解和其余的分成两个作业：Harbor 的 n_attempts 对作业里的每个智能体都生效。

        一个试次都没写出评分时把没跑起来的作业目录改名留作排查（jobs/<name>.start-failed），从头再跑一次，输出写进 jobs/<name>.retry.log。
        原因是启动噪声而不是分支的问题：Harbor 启动时用一个小容器探测内核是否支持网络隔离，探测 30 秒超时就拒绝 network_mode=no-network 的题目，
        多个作业同时启动时偶尔会超时。
        例：同时验收 7 个分支时，qutebrowser-c09e143-dehint 的参考解作业第一次一个试次都没跑起来，第二次 5 个试次都出了评分。
        """
        config = {
            "job_name": name,
            "jobs_dir": str(jobs),
            "n_attempts": attempts,
            "n_concurrent_trials": concurrency(),
            "datasets": [{"path": str(directory.parent), "task_names": [directory.name]}],
            "environment": {"type": "docker", "delete": True},
            "agents": agents,
        }
        path = jobs / f"{name}-config.json"
        write_json(path, config)
        for suffix in ("", ".retry"):
            if suffix and (jobs / name).exists():
                (jobs / name).rename(jobs / f"{name}.start-failed")
            with (jobs / f"{name}{suffix}.log").open("wb") as log:
                subprocess.run(["bash", str(ENTRY), "--config", str(path), "-y"], cwd=REPO_ROOT,
                               stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            if list((jobs / name).glob("*/result.json")):
                break

    def _replay_agent(self, jobs: Path, branch_id: str, entry: dict[str, Any]) -> dict[str, Any]:
        """为一份补丁准备回放用的"来源作业"，返回 Harbor 配置里的补丁回放智能体。

        Harbor 的 PatchReplayAgent 在来源作业里找 task_name 等于当前任务目录名的试次，回放它 agent/model.patch。
        例：标签是 round-1 时建的是 jobs/sources/round-1/instance_<分支号>__source/{result.json, agent/model.patch}，
          result.json 只写 task_name，智能体的 source_job 指向 jobs/sources/round-1。
        """
        source = jobs / "sources" / entry["label"] / f"instance_{branch_id}__source"
        (source / "agent").mkdir(parents=True)
        write_json(source / "result.json", {"task_name": branch_id})
        shutil.copy2(self.package_dir / entry["file"], source / "agent" / "model.patch")
        return {"import_path": "patch_replay:PatchReplayAgent", "model_name": "replay", "kwargs": {"source_job": str(source.parent)}}

    def _report(self, jobs: Path, directory: Path, plan: dict[str, Any], patches: list[dict[str, Any]], verifier: str) -> dict[str, Any]:
        """读回两个作业的试次，逐项对照预期，写出自洽的验收报告（形状见 acceptance() 的说明）。

        异常单列在 anomalies 里，任何一条异常都让 passed 为假：报错的试次和没应用上的补丁说明这次验收本身没量准，不能当成"补丁没通过"。
        """
        required = native_results.required_tests(read_json(directory / "tests" / "config.json"))
        oracle = native_results.acceptance_rows(jobs / "oracle", "oracle")
        negatives = native_results.acceptance_rows(jobs / "negatives", "nop")
        anomalies: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        for row in oracle + negatives:
            if row["error"] or row["reward"] is None:
                anomalies.append({"trial": row["trial"], "agent": row["agent"], "kind": "trial-error",
                                  "detail": row["error"] or "没有评分"})
        rewards = [row["reward"] for row in oracle]
        expected = plan["oracle"]["reward"]
        stable = bool(rewards) and all(reward == expected for reward in rewards)
        checks.append({"name": f"参考解 {plan['oracle']['attempts']} 次都得 {expected} 分", "ok": stable})
        nop = [row["reward"] for row in negatives if row["agent"] == "nop"]
        checks.append({"name": f"什么都不做得 {plan['nop']['reward']} 分",
                       "ok": bool(nop) and all(reward == plan["nop"]["reward"] for reward in nop)})
        rows = []
        for entry in patches:
            row = next((item for item in negatives if item["agent"] == entry["label"]), None)
            if row is None:
                anomalies.append({"label": entry["label"], "kind": "missing-trial"})
                continue
            expect = entry["expect"][verifier]
            failed = native_results.failed_required(row["tests"], required)
            item: dict[str, Any] = {"label": entry["label"], "patch": entry["file"], "expected": expect["reward"],
                                    "reward": row["reward"], "failed_required": failed}
            if "fails" in expect:
                item["expected_failed"] = sorted(expect["fails"])
                item["only_observed"] = sorted(set(failed) - set(expect["fails"]))
                item["only_expected"] = sorted(set(expect["fails"]) - set(failed))
            broken = any(item.get(key) for key in ("only_observed", "only_expected"))
            if row["replay"] and row["replay"].get("apply_rc") not in (None, 0):
                anomalies.append({"trial": row["trial"], "agent": entry["label"], "kind": "patch-not-applied",
                                  "detail": (row["replay"].get("apply_out") or "")[-600:]})
                broken = True
            name = f"{entry['label']}：得 {expect['reward']} 分"
            checks.append({"name": name + ("，只挂在列出的必过测试上" if "fails" in expect else ""),
                           "ok": row["reward"] == expect["reward"] and not broken})
            rows.append(item)
        return {
            "method": "harbor-container-scoring",
            "passed": not anomalies and all(check["ok"] for check in checks),
            "verifier": verifier,
            "oracle": {"expected": expected, "attempts": plan["oracle"]["attempts"], "rewards": rewards,
                       "pass^k": 1.0 if stable else 0.0},
            "nop": {"expected": plan["nop"]["reward"], "rewards": nop},
            "patches": rows,
            "checks": checks,
            "anomalies": anomalies,
            "path": str(jobs),
        }


class DefaultTask(SWEBenchProTask):
    """没有自定义逻辑的默认题包：原题原样复制，题面不换片段，也不覆盖文件。"""


class SWEBenchProService(BranchService):
    """SWE-bench Pro v2 的任务清单、分支目录、验收与运行提交。"""

    def __init__(self, repo_root: str | Path):
        """定位题包目录、分支目录与运行记录目录。

        题包在 task-packages/tasks/，分支在 task-packages/branches/，都在 benchmarks/swe-bench-pro-v2/ 下；运行记录在 output/runs/。
        """
        self.repo_root = Path(repo_root)
        self.bench_dir = BENCH_DIR
        self.tasks_dir = BENCH_DIR / "task-packages" / "tasks"
        self.runs = runs_root()
        super().__init__(BENCH_DIR / "task-packages" / "branches")

    def packages(self) -> list[dict[str, Any]]:
        """列出全部题包的 manifest.json（按题号排序的原始字典）。"""
        return [read_json(path) for path in sorted(self.tasks_dir.glob("*/manifest.json"))]

    def describe(self, task_id: str) -> dict[str, Any]:
        """读取指定题目的 manifest.json；task_id 先经 identifier 校验，题目不存在时抛 FileNotFoundError。"""
        return read_json(self.tasks_dir / identifier(task_id) / "manifest.json")

    def instance_id(self, task_id: str) -> str:
        """这道题在题库里的完整实例名，取自清单的 runtime.instance_id；例：qutebrowser-c09e143 对应 instance_qutebrowser__qutebrowser-c09e1439…。"""
        return str(self.describe(task_id)["runtime"]["instance_id"])

    def source(self, task_id: str) -> Path:
        """这道题的原题目录：清单 runtime.source 写的路径，相对评测目录；例：datasets/v2/tasks/<实例名>。"""
        return self.bench_dir / str(self.describe(task_id)["runtime"]["source"])

    def package(self, task_id: str) -> SWEBenchProTask:
        """按路径动态加载指定题目的 task.py（没有 task.py 时用 DefaultTask）。

        题包目录 task-packages/tasks/<题号>/ 必须有 manifest.json，否则抛 InterfaceError。
        有 task.py 时把它当模块执行（模块名 swebench_pro_tasks.<题号>），取其中的 Task 类；这是题包自己的代码，每次调用都重新加载一遍。
        原题目录取清单里 runtime.source 指的位置。
        """
        task_id = identifier(task_id)
        directory = self.tasks_dir / task_id
        if not (directory / "manifest.json").is_file():
            raise InterfaceError(f"{BENCHMARK} 任务包不存在：{task_id}")
        task_cls = DefaultTask
        if (directory / "task.py").is_file():
            spec = spec_from_file_location(f"swebench_pro_tasks.{task_id}", directory / "task.py")
            module = module_from_spec(spec)
            spec.loader.exec_module(module)
            task_cls = module.Task
        return task_cls(directory, self.source(task_id))

    def command(self, record: dict[str, Any]) -> list[str]:
        """为一次运行生成两个 Harbor 作业配置，返回评测入口的命令（不含凭据）。

        配置由统一入口的 swepro.configure 按项目声明生成（并发取自 WorkBuddy 的作业配置，执行器参数取自执行器的默认配置，模型取自 llm.yaml），
        它默认跑的是题库目录；这里把两个配置里的题目来源换成分支目录、只选这一个分支，再把 plan.json 写到配置旁边（评测入口的 evaluate.py 从那里读执行器）。
        生成的文件都在运行目录里：generate-config.json（模型解题）、native-config.json（官方 verifier 复评）和 plan.json。
        例：命令是 ['bash', '<评测目录>/run.sh', '--generate', '<运行目录>/generate-config.json', '--config', '<运行目录>/native-config.json']。
        """
        use_baseline()
        from baseline.core import Suite
        from baseline.swepro import configure

        run = Path(record["path"])
        plan: dict[str, Any] = {"run_dir": str(run), "selected_task_ids": [record["branch_id"]], "config_files": {}}
        configure(Suite(REPO_ROOT), plan, ENTRY, agent(), None)
        dataset = {"path": str(self.branches_dir), "task_names": [record["branch_id"]]}
        for path, config in plan["config_files"].items():
            write_json(Path(path), {**config, "datasets": [dataset]})
        write_json(run / "plan.json", plan)
        return plan["commands"][0]["argv"]

    def run(self, branch_id: str, config: dict[str, Any] | None = None, *, slot: int = 0) -> dict[str, Any]:
        """提交分支评测；dry_run=True 只返回命令和 planned 状态。

        config 只接受 dry_run 一个键，且必须是布尔值。
        这与 run_profiles() 的声明配套：原生档位不接受额外参数，用哪个执行器和模型由项目配置决定，传别的键不会生效，所以直接拒绝（ValueError）。
        分支要先通过验收（acceptance.json 的 passed 为真），否则抛 InterfaceError。

        通过检查后，在 output/runs/ 下建一个运行目录并写入 run.json（状态 queued）。
        - 干跑：把状态改成 planned 并附上将要执行的命令，直接返回，不启动任何进程；
        - 正式提交：要求环境里有求解模型的凭据（变量名取自 llm.yaml），没有则抛 InterfaceError；
          然后以独立会话启动后台 worker（python -B -m env_interface.adapters.swebench_pro.worker），worker 执行命令并把评分写回运行记录。
        slot 是 Studio 的并发槽位，这里不使用：并发由 Harbor 作业配置里的 n_concurrent_trials 决定。
        """
        config = config or {}
        if set(config) - {"dry_run"} or ("dry_run" in config and type(config["dry_run"]) is not bool):
            raise ValueError("本评测仅支持布尔值 dry_run")
        dry_run = config.get("dry_run", False)
        branch = self.get_branch(branch_id)
        report = self.acceptance_report(branch_id)
        if not report or not report.get("passed"):
            raise InterfaceError(f"分支未通过验收，不能提交运行：{branch_id}")
        model = solver()
        if not dry_run and not os.environ.get(model["api_key_env"]):
            raise InterfaceError(f"请先在环境里设置 {model['api_key_env']}")
        directory, record = create_run(
            self.runs, branch_id, config, benchmark=BENCHMARK, task_id=branch["task_id"], params=branch.get("params", {}),
            experiment=branch.get("experiment", {}), model=model["model"], results=[])
        command = self.command(record)
        if dry_run:
            return finish(directory, record, "planned", command=command)
        worker = [sys.executable, "-B", "-m", "env_interface.adapters.swebench_pro.worker", str(directory), *command]
        return submit(directory, record, worker, self.repo_root)

    def get_run(self, run_id: str) -> dict[str, Any]:
        """按 run_id 读取运行记录；run_id 先经 identifier 校验，记录不存在时抛 FileNotFoundError。"""
        directory = locate([self.runs], run_id)
        return read_json(directory / "run.json")
