"""SkillsBench v1.1 的任务基类与分支服务：清单加载、四层装配、Oracle 验收与评测提交。

上游是 adapter.py（把统一接口的请求转到这里）；下游是 env_interface/layers 的四层装配、评测自己的入口脚本 run_skillbench，以及读评分的 results.py。
涉及的目录都在 benchmarks/skillsbench-v1.1/ 下：

    task-packages/tasks/<题号>/      题包源码：manifest.json 与 task.py（覆写 generate 等），按需配 plugin.ts、
                                     rules.py、notify.txt。有 task.py 就动态加载其中的 Task 类，否则用 DefaultTask
    skillsbench/tasks/<题号>/        上游只读原题：task.md、environment/、verifier/、oracle/
    task-packages/branches/<分支>/   物化出来的分支，含 branch.json 与 acceptance.json
    output/runs/<run_id>/            运行记录 run.json，原生输出写进 native/；Oracle 验收的输出在 runs/oracle-<编号>/

分支的构建与发布由基类 BranchService 负责：它在 branches/ 下的临时目录里调 package.generate(work, params)，各层把文件写进 work，
  写完 branch.json 后整目录改名发布。
SkillsBenchTask 给 task.py 的 generate 提供两道入口：
prepare() 复制原题、写题面与时限；feedback() 按档位装插件或障碍机关。
run() 只接受 dry_run 一个配置，把原生命令交给后台 worker 去跑。
"""
from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from ...core import layout
from ...core.branch_service import BranchService
from ...core.runs import create_run, finish, submit
from ...core.task_package import TaskPackage
from ...layers import AgentLayer, FeedbackLayer, InitialStateLayer, InteractionLayer, LayerContext, split_task_md
from ...protocol import InterfaceError
from .results import read_trial
from tools.records import identifier, new_id, read_json, write_json

BENCH_DIR = Path(__file__).resolve().parents[3] / "benchmarks" / "skillsbench-v1.1"


def identity() -> str:
    """运行者身份，取自环境变量 SKILLSBENCH_IDENTITY（缺省 env-interface）。

    作为 run_skillbench 的第一个参数传入。
    脚本只接受字母、数字、点、短横线和下划线，identifier() 在这里先行校验，不合法时抛 ValueError。
    身份也是脚本不带 --jobs-dir 时缺省输出目录的第一层 output/<身份>/。
    """
    return identifier(os.environ.get("SKILLSBENCH_IDENTITY", "env-interface"))


def output() -> Path:
    """新运行统一写入评测 output 下的 runs/。

    返回 benchmarks/skillsbench-v1.1/output/runs，运行记录（run-<编号>/）和 Oracle 验收的输出（oracle-<编号>/）都在它下面。
    路径由 core.layout.runs_dir 给出，各评测 output/ 的布局以那里为唯一出处。
    """
    return layout.runs_dir(BENCH_DIR.parents[1], "skillsbench-v1.1")


class SkillsBenchTask(TaskPackage):
    """SkillsBench 任务基类：组合四层 EnvLayer 完成分支构建与 Oracle 验收，子类可按需替换任一层。

    四个层对象是类属性，由 SkillsBenchService.package 加载的题包 task.py 里的 Task 类按需替换或沿用。
    BranchService 调 generate() 时进入子类覆写的版本。
    典型写法见分支 econ-detrending-correlation-hard-final 对应题包的 task.py：prepare() → 删除技能 → feedback(mode, revise=…, mislead=…)。
    """

    bench_dir = BENCH_DIR
    agent_layer: AgentLayer = AgentLayer()
    initial_state_layer: InitialStateLayer = InitialStateLayer(agent_layer)
    interaction_layer: InteractionLayer = InteractionLayer(agent_layer)
    feedback_layer: FeedbackLayer = FeedbackLayer(interaction_layer)

    def __init__(self, directory: str | Path, source: str | Path):
        """绑定题包源码目录（含 manifest.json / plugin.ts / rules.py）与上游只读原题目录。

        directory 下的 manifest.json 读入后交给 TaskPackage 校验成 TaskSpec。
        例：SkillsBenchService.package ('econ-detrending-correlation') 传入的是 task-packages/tasks/econ-detrending-correlation 与 skillsbench/tasks/econ-detrending-correlation。
        """
        self.package_dir = Path(directory)
        super().__init__(read_json(self.package_dir / "manifest.json"), source)

    def context(self, directory: Path, params: dict[str, Any], *, with_instruction: bool = True) -> LayerContext:
        """构造传递给各 EnvLayer 的统一 LayerContext。

        with_instruction 为假时不渲染题面，instruction 留空串：feedback() 这样用，因为装插件和障碍机关只需要题号、题包目录、manifest 里的 runtime 等信息，
          不必渲染整段题面。
        """
        return LayerContext(
            task_id=self.spec.id,
            source=self.source,
            package_dir=self.package_dir,
            directory=directory,
            params=params,
            manifest=self.manifest,
            instruction=self.instruction(params) if with_instruction else "",
        )

    def original_instruction(self) -> str:
        """原题题面正文（去除 task.md 开头 YAML 头）。

        例：econ-detrending-correlation 的原题正文以 '\nIn macroeconomics' 开头，开头的换行来自 task.md 里分隔线之后的那个空行。
        """
        return split_task_md((self.source / "task.md").read_text(encoding="utf-8"))[1]

    def instruction_extra(self, params: dict[str, Any]) -> str:
        """追加在原题正文末尾的补充说明；子类按参数覆写。

        默认什么都不加。
        例：exam-block-sequencing 的题包按 deliverable_first_hint 覆写本方法，取 detailed 时在正文后追加一段"先写哪几个交付物"的说明。
        """
        return ""

    def instruction(self, params: dict[str, Any]) -> str:
        """分支题面正文：原题正文 + instruction_extra(params)。"""
        return self.original_instruction() + self.instruction_extra(params)

    def task_md(self, params: dict[str, Any]) -> str:
        """完整分支 task.md（含按 agent_timeout_sec 调整的 YAML 头）。"""
        return self.initial_state_layer.render_task_md(self.source, self.instruction(params), params.get("agent_timeout_sec"))

    def prepare(self, directory: Path, params: dict[str, Any]) -> None:
        """执行 initial_state 与 agent 两层装配：复制原题、写 task.md、裁剪终点测试、合并 OpenCode 配置。

        先跑 initial_state_layer.apply（copy_task → write_instruction → prune_tests），
          再跑 agent_layer.apply（params 里有 agent_model / agent_permissions / opencode_config 时才写 opencode.json 与 Dockerfile）。
        题包 task.py 的 generate 通常第一步就调它，之后再做自己的改动。
        """
        ctx = self.context(directory, params)
        self.initial_state_layer.apply(ctx)
        self.agent_layer.apply(ctx)

    def feedback(self, directory: Path, mode: str, with_verifier: bool = False, revise: bool = False, mislead: bool = False, late: bool = False) -> None:
        """委托 feedback_layer 装配哨兵、宿主机规则脚本或 OpenCode 插件。

        mode 是 feedback 维度的档位；revise / late 对应 input_revision 的 once / late，
          mislead 对应 environment_note 的 misleading；with_verifier 只在 observe / sync 档有意义（见 InteractionLayer. install_plugin）。
        这里用的上下文只有 {'feedback': mode} 一项参数，不渲染题面。
        例：分支 econ-detrending-correlation-hard-final 的 task.py 调的是 self.feedback(directory, 'disturb-final-3', revise=True, mislead=True)。
        """
        ctx = self.context(directory, {"feedback": mode}, with_instruction=False)
        self.feedback_layer.install(ctx, mode, with_verifier=with_verifier, revise=revise, mislead=mislead, late=late)

    def acceptance(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """调用 `./run_skillbench oracle` 执行 BenchFlow Oracle 验收，返回 reward 与测试汇总。

        Oracle 是原题自带的参考解（分支目录的 oracle/）。
        本方法在 output/runs/ 下新建 oracle-<编号>/，
          执行 `./run_skillbench oracle <分支> --jobs-dir <该目录> --concurrency <SKILLSBENCH_CONCURRENCY，缺省 1>`，阻塞到脚本结束，
          脚本的输出写进该目录的 launch.log，然后用 read_trial 读评分。
        passed 的条件三者同时成立：退出码为 0、reward 等于 1、没有 error，即参考解在改造后的分支上仍然拿满分。
        例：分支 econ-detrending-correlation-hard-final 的验收报告是 {'method': 'benchflow-oracle', 'passed': True, 'exit_code': 0, 'reward': 1.0, 'error': None, 'tests': {'passed': 4, 'failed': 0, 'tests': 4}}，
          另有 path（验收输出目录）和 result_path（命中的 result.json）。
        """
        branch_id = directory.name
        run_dir = output() / new_id("oracle")
        run_dir.mkdir(parents=True)
        cmd = ["./run_skillbench", "oracle", branch_id, "--jobs-dir", str(run_dir), "--concurrency", os.environ.get("SKILLSBENCH_CONCURRENCY", "1")]
        with (run_dir / "launch.log").open("wb") as log_file:
            proc = subprocess.run(cmd, cwd=self.bench_dir, stdout=log_file, stderr=subprocess.STDOUT)
        result = read_trial(run_dir, branch_id)
        return dict(method="benchflow-oracle", passed=proc.returncode == 0 and result.get("reward") == 1 and not result.get("error"), path=str(run_dir), exit_code=proc.returncode, **result)


class DefaultTask(SkillsBenchTask):
    """无自定义 generate 逻辑的默认题包：仅执行公共 prepare。"""

    def generate(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """默认生成流程：调用 prepare 并返回空统计字典。

        返回值写进 branch.json 的 facts；子类的 generate 返回的字典也落在那里，
          例如分支 econ-detrending-correlation-hard-final 的 facts 记着四个参数的取值。
        """
        self.prepare(directory, params)
        return {}


class SkillsBenchService(BranchService):
    """管理 SkillsBench 任务包清单、分支目录、Oracle 验收与评测提交。"""

    def __init__(self):
        """定位 tasks/ 源码目录、branches/ 产物目录与仓库根目录。

        题包在 task-packages/tasks/，分支在 task-packages/branches/，都在 benchmarks/skillsbench-v1.1/ 下。
        """
        super().__init__(BENCH_DIR / "task-packages" / "branches")
        self.tasks_dir = BENCH_DIR / "task-packages" / "tasks"
        self.repo_root = BENCH_DIR.parents[1]

    def packages(self) -> list[dict[str, Any]]:
        """只列已有原题的任务包，例：未下载 tasks/<题号>/task.md 时不能预览该题。"""
        originals = BENCH_DIR / "skillsbench" / "tasks"
        return [read_json(p) for p in sorted(self.tasks_dir.glob("*/manifest.json"))
                if (originals / p.parent.name / "task.md").is_file()]

    def describe(self, task_id: str) -> dict[str, Any]:
        """读取指定题目的 manifest.json。

        task_id 先经 identifier 校验；题目不存在时 read_json 抛 FileNotFoundError。
        """
        return read_json(self.tasks_dir / identifier(task_id) / "manifest.json")

    def package(self, task_id: str) -> SkillsBenchTask:
        """按路径动态加载指定题目的 task.py（无 task.py 时使用 DefaultTask）。

        题包目录 task-packages/tasks/<题号>/ 必须有 manifest.json，否则抛 InterfaceError。
        有 task.py 时把它当模块执行（模块名 skillsbench_tasks.<题号>），取其中的 Task 类；这是题包自己的代码，每次调用都重新加载一遍。
        原题目录固定取 skillsbench/tasks/<题号>/。
        例：package('econ-detrending-correlation') 返回 task.py 里的 Task 实例，
          它的 source 指向 benchmarks/skillsbench-v1.1/skillsbench/tasks/econ-detrending-correlation。
        """
        task_id = identifier(task_id)
        directory = self.tasks_dir / task_id
        if not (directory / "manifest.json").is_file():
            raise InterfaceError(f"skillsbench-v1.1 任务包不存在：{task_id}")
        task_cls = DefaultTask
        if (directory / "task.py").is_file():
            spec = spec_from_file_location(f"skillsbench_tasks.{task_id}", directory / "task.py")
            module = module_from_spec(spec)
            spec.loader.exec_module(module)
            task_cls = module.Task
        return task_cls(directory, BENCH_DIR / "skillsbench" / "tasks" / task_id)

    def run(self, branch_id: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """提交分支评测；dry_run=True 只返回命令和 planned 状态。

        config 只接受 dry_run 一个键，且必须是布尔值（None 与空字典按 False 处理）。
        这与 run_profiles() 的声明配套：原生档位 accepts 为空、没有预算策略，用哪个 Agent 和模型由 run_skillbench 自己决定，传别的键不会生效，
          所以直接拒绝（ValueError）而不是悄悄忽略。
        dry_run 决定要不要真的启动容器和模型，字符串 'false' 这样的值按真值判断会变成正式运行，所以类型不符也拒绝。

        通过检查后，两种情况都会在 output/runs/ 下建一个运行目录并写入 run.json（状态 queued）。
        区别在此之后：
        - 干跑：把状态改成 planned 并附上将要执行的命令，直接返回，不启动任何进程，也不要求凭据；
        - 正式提交：要求环境里有 CLI_PROXY_API_KEY，没有则抛 InterfaceError（这一步在建运行目录之前，
            失败不留记录）；然后以独立会话启动后台 worker（python -B -m env_interface.adapters.skillsbench.worker），worker 把状态改为 running 并执行命令，
            输出写进运行目录的 launch.log。

        命令是 bash run_skillbench <身份> <分支> --jobs-dir <运行目录>/native：run_skillbench 在 task-packages/branches/ 下按同名目录找到分支，
          位置参数只收题目 ID，所以输出目录必须用 --jobs-dir 给出。
        这个目录事先不存在，BenchFlow 会在它下面建一层 <日期>__<时间>/ 再放试次，与适配器 trace_layout 的第一个位置模式相对应；
        worker 结束后到运行目录下读评分。
        例：run('xlsx-recover-data-original', {'dry_run': True}) 返回的记录形如
        {'benchmark': 'skillsbench-v1.1', 'run_id': 'run-20261216T174011-3012d576',
         'branch_id': 'xlsx-recover-data-original', 'status': 'planned', 'config': {'dry_run': True},
         'command': ['bash', '…/run_skillbench', 'env-interface', 'xlsx-recover-data-original',
                     '--jobs-dir', '…/native'], …}
        """
        config = config or {}
        if set(config) - {"dry_run"} or ("dry_run" in config and type(config["dry_run"]) is not bool):
            raise ValueError("SkillsBench 仅支持布尔值 dry_run")
        dry_run = config.get("dry_run", False)
        if not dry_run and not os.environ.get("CLI_PROXY_API_KEY"):
            raise InterfaceError("请先按 SkillsBench 文档设置 CLI_PROXY_API_KEY")
        directory, record = create_run(output(), branch_id, config, benchmark="skillsbench-v1.1")
        cmd = ["bash", str(BENCH_DIR / "run_skillbench"), identity(), branch_id, "--jobs-dir", str(directory / "native")]
        if dry_run:
            return finish(directory, record, "planned", command=cmd)
        write_json(directory / "run.json", record)
        worker = [sys.executable, "-B", "-m", "env_interface.adapters.skillsbench.worker", str(directory), *cmd]
        return submit(directory, record, worker, self.repo_root)

    def get_run(self, run_id: str) -> dict[str, Any]:
        """按 run_id 读取运行记录。

        只在 output/runs/<run_id>/run.json 一处查找。
        run_id 先经 identifier 校验，拼出的路径不会越出 runs/；
        记录不存在时抛 FileNotFoundError。
        例：get_run('run-20261216T174011-3012d576') 返回上面 run() 例子里那条 planned 记录。
        """
        path = output() / identifier(run_id) / "run.json"
        if not path.is_file():
            raise FileNotFoundError(f"运行记录不存在：{run_id}")
        return read_json(path)
        raise FileNotFoundError(f"运行记录不存在：{run_id}")
