"""Terminal-Bench 的题包与分支服务：在任务包解释器里做参数校验、分支物化、验收和运行提交。

上游有两处：worker.main()（adapter 经子进程调用），以及评测自带的题包网页（task-packages/server.py，
  经 task_framework.task_package_service 导入 TerminalBenchService）。
下游是 core.branch_service.BranchService（分支目录与 acceptance.json 的读写）、题包里的 tasks.<题目 ID>.Task 和 tasks._suite_v2.SuiteV2（题面、生成、验收）、runner.EvaluationRunner（提交评测）、results（读取运行产物）。

一道题的题包在 <项目根>/benchmarks/terminal-bench-2.1/task-packages/tasks/<题目 ID>/ 下：manifest.json 是四层清单，
  task.py 里的 Task 类实现题面、生成和验收。
物化出的分支在 branches/<branch_id>/，例如：

    branches/nginx-request-logging-hard-suite-v2.1-interaction/
    ├── branch.json         记录：task_id、params、changes、experiment、facts、instruction、path 等
    ├── acceptance.json     运行过验收才有：passed、method、checks[]
    ├── task.toml、instruction.md、environment/、tests/    Harbor 题目目录的四样内容

参数有三层：清单里的维度（mode、suite_v21 等）、版本化预设的有效参数（如 {'mode': 'generated', 'suite_v21': 'interaction'}）和旧生成器自己的参数。
本模块的三个类各管一段：TerminalBenchTask 加载一道题，VersionedTask 在三层参数之间换算，TerminalBenchService 提供分支与运行的服务。
"""

from importlib import import_module
from pathlib import Path

from ...core.branch_service import BranchService
from ...core.task_package import TaskPackage
from ...editor.compose import compose as compose_params
from tools.records import identifier, read_json
from .spec import SUITES, TerminalBenchTaskSpec, group_layers


# 评测目录 <项目根>/benchmarks/terminal-bench-2.1；TerminalBenchTask 用它定位原题目录 datasets/tasks/<题目 ID>/。
BENCH = Path(__file__).resolve().parents[3] / "benchmarks/terminal-bench-2.1"


class TerminalBenchTask(TaskPackage):
    """一道题的任务包：读 manifest.json，绑定原题目录；各题的 Task 类（tasks/<题目 ID>/task.py）继承它。

    directory 是 tasks/<题目 ID>/，benchmark_root 是评测目录，原题目录是它下面的 datasets/tasks/<题目 ID>/。
    原题目录提供 instruction.md、tests/、task.toml，生成和验收都从它出发。
    self.manifest 保留清单原文，self.spec 是校验后的 TerminalBenchTaskSpec。
    """

    def __init__(self, directory, benchmark_root):
        """按公共 TaskPackage 校验清单，再保留一份清单原文。

        原题目录取 <benchmark_root>/datasets/tasks/<清单里的 id>/。
        """
        manifest = read_json(directory / "manifest.json")
        super().__init__(TerminalBenchTaskSpec.model_validate(manifest),
                         benchmark_root / "datasets/tasks" / manifest["id"])
        self.manifest = manifest

    def normalize(self, selection):
        """补全并校验参数之后，去掉 suite_v21 这个键再返回。

        suite_v21 由 V2.1 预设在更外层处理（tasks._suite_v2.SuiteV2），不属于生效参数。
        旧生成器（tasks/_hard_base.py、tasks/_contrast.py）把 normalize() 的结果原样写进分支的 tests/selection.json，容器里的评分器按这个结构读取。
        所以这里去掉 suite_v21，保持那个结构不变。
        例：题目 cancel-async-tasks 上，normalize({'mode': 'generated', 'suite_v21': 'interaction'}) 返回
        {'mode': 'generated', 'goal': 'complete', 'task_count': 8, 'max_concurrent': 2, 'cleanup': 'sync', 'suite_v11': 'legacy', 'suite_v12': 'legacy', 'suite_v2': 'legacy'}。
        """
        values = super().normalize(selection)
        values.pop("suite_v21", None)
        return values


class VersionedTask(TaskPackage):
    """把一道题接到 V2 版本化预设上：分支记录用统一参数，题面、生成和验收交给预设既有的代码。

    task 是 TerminalBenchTask，suite 是 tasks._suite_v2.SuiteV2(task)。
    三个入口都先把记录里的 params 换算成预设的有效参数（effective_params），再调用 suite 的同名方法。
    """

    def __init__(self, task, suite):
        super().__init__(task.spec, task.source)
        self.suite = suite

    def effective_params(self, params):
        """把分支记录里的 params 换算成预设的有效参数，返回 self.suite.normalize() 的结果。

        SUITES 里的键（suite_v11、suite_v12、suite_v2、suite_v21）取值为 "legacy" 表示不启用，换算时去掉。
        早先的分支记录没有这些键，用"缺失"表示 legacy；去掉值为 legacy 的键之后，两种记录得到同一个字典。
        例（题目 cancel-async-tasks）：{'mode': 'generated', 'suite_v21': 'interaction'} 得到 {'mode': 'generated', 'suite_v21': 'interaction'}；
        {'mode': 'original', 'suite_v21': 'legacy'} 得到 {'mode': 'original', 'goal': 'complete', 'task_count': 8, 'max_concurrent': 2, 'cleanup': 'sync'}。
        """
        selected = {key: value for key, value in params.items() if key not in SUITES or value != "legacy"}
        return self.suite.normalize(selected)

    def instruction(self, params):
        """按参数返回题面：先换算成有效参数，再交给 suite.instruction()。"""
        return self.suite.instruction(self.effective_params(params))

    def generate(self, directory, params):
        """生成分支目录，返回写进分支记录 facts 的字典：先换算成有效参数，再交给 suite.generate()。"""
        return self.suite.generate(directory, self.effective_params(params))

    def acceptance(self, directory, params):
        """验收一个分支目录：先换算成有效参数，再交给 suite.acceptance()。"""
        return self.suite.acceptance(directory, self.effective_params(params))


class TerminalBenchService(BranchService):
    """Terminal-Bench 的分支服务：在公共 BranchService 之上补充题包加载、运行提交和网页用的读取。

    分支的预览、增删改和验收用公共 BranchService；本类补充题包加载和运行提交，另有评测自带网页要用的运行与轨迹读取。
    branches 是分支目录，None 时取 task_framework.paths.BRANCHES（环境变量 TB21_PACK_BRANCHES，
      否则 task-packages/branches）；output 是运行记录的根目录，None 时取 TB21_PACK_OUTPUT，否则 output/task-packages。
    """

    def __init__(self, branches=None, output=None):
        """按上面两个参数构造；它们决定本服务读写哪个分支目录、把运行记录写到哪个目录。"""
        from .worker import configure_paths

        # configure_paths() 让 tasks、task_framework 可以导入，所以要先于下面两个导入调用。
        configure_paths()
        from task_framework.paths import BRANCHES, ROOT, STORE
        from .runner import EvaluationRunner

        super().__init__(BRANCHES if branches is None else branches)
        self.tasks_dir = ROOT / "tasks"
        self.evaluation = EvaluationRunner(STORE if output is None else output, self.branches_dir)

    def packages(self):
        """全部题包的 manifest.json 原文，按题目 ID 排序。"""
        return [read_json(path) for path in sorted(self.tasks_dir.glob("*/manifest.json"))]

    def describe(self, task_id):
        """一道题的 manifest.json 原文。

        与 adapter.describe() 不同，这里不附 native_run。
        """
        return read_json(self.tasks_dir / identifier(task_id) / "manifest.json")

    def package(self, task_id):
        """加载一道题：tasks/<题目 ID>/manifest.json 必须存在，task.py 里要有 Task 类；用 SuiteV2 包装后返回。

        题目目录里没有清单时抛 ValueError('任务包不存在：<题目 ID>')。
        题目模块导入失败（有语法错误或依赖缺失）时异常原样抛出。
        """
        from tasks._suite_v2 import SuiteV2

        task_id = identifier(task_id)
        directory = self.tasks_dir / task_id
        if not (directory / "manifest.json").is_file():
            raise ValueError(f"任务包不存在：{task_id}")
        task_class = import_module(f"tasks.{task_id}").Task
        task = task_class(directory, BENCH)
        return VersionedTask(task, SuiteV2(task))

    def compose(self, task_id, selection=None, *, parent_branch_id=None):
        """校验参数组合并按四层归类（不写磁盘），返回 {task_id, params, layers, changes, comparability}。

        基线默认是清单的原题默认值；给了 parent_branch_id 时以那个分支的参数为基线，changes 表示相对它的差异。
        对照分支必须属于同一道题，否则抛 ValueError('对照分支应来自同一个任务包')。
        例：compose('nginx-request-logging', {'mode': 'generated', 'suite_v21': 'interaction'}) 的 layers 里，
          initial_state 是 mode='generated' 加三个值为 'legacy' 的 suite_v11、suite_v12、suite_v2，
          interaction 是 {'suite_v21': 'interaction'}，feedback 是 {'rate_scope': 'site'}，agent 是 {}；
        changes 里 suite_v21 一项是 {'before': 'legacy', 'after': 'interaction', 'layer': 'interaction', 'layers': ['interaction']}。
        """
        spec = TerminalBenchTaskSpec.model_validate(self.describe(task_id))
        baseline = spec.defaults
        if parent_branch_id:
            parent = self.get_branch(parent_branch_id)
            if parent["task_id"] != task_id:
                raise ValueError("对照分支应来自同一个任务包")
            baseline = spec.normalize(parent["params"])
        return group_layers(spec, compose_params(spec, selection, baseline=baseline))

    def preview(self, task_id, selection=None):
        """校验参数并渲染最终题面（不写磁盘）：compose() 的结果加一项 instruction。

        例：preview('nginx-request-logging', {'mode': 'generated', 'suite_v21': 'interaction'}) 的 instruction 共 2620 个字符，
          开头是原题题面，结尾是 V2.1 交互分支的 Stage submission 提交说明。
        """
        package = self.package(task_id)
        composed = self.compose(task_id, selection)
        return {**composed, "instruction": package.instruction(composed["params"])}

    def branch_records(self):
        """评测自带网页的分支列表：每个分支的 branch.json 原文，新的在前。

        与 BranchService.branches() 的摘要不同，这里带 changes、experiment、facts、instruction 等完整字段；
        验收报告由网页自己另调 acceptance_report() 合并。
        """
        return [read_json(path) for path in sorted(self.branches_dir.glob("*/branch.json"), reverse=True)]

    def run(self, branch_id, config=None):
        """提交一个已验收分支的评测，返回 runner.submit() 写出的运行记录。
        规则按检查顺序：

        1. dry_run 从 config 里取出，必须是布尔值；它不随其余参数进入运行配置；
        2. 分支必须存在（get_branch）；
        3. 分支必须验收通过：读分支目录的 acceptance.json，没有报告或 passed 不为 True 时抛 ValueError('请先完成该分支的 acceptance 验收')。
           验收报告只在运行验收时重写，物化和更新分支都会使它消失，所以改过的分支要重新验收才能提交；
        4. 把题包清单的 run_defaults 交给 submit() 作为题目包默认预算。

        例：对 nginx-request-logging-hard-suite-v2.1-interaction 调用 run(branch_id, {'harness': 'rrsi-terminus2', 'model': 'glm-5.3-flash-workbuddy'})，
          返回的记录状态是 queued，
          config 与磁盘上的 run-20261215T023058-490a0328 相同：harness、model、repeats=1、harness_revision（基线 commit）、timeout_sec=900、output_tokens=32768、context_window=131072、reasoning_effort='high'。
        """
        config = dict(config or {})
        dry_run = config.pop("dry_run", False)
        if type(dry_run) is not bool:
            raise ValueError("dry_run 应为布尔值")
        branch = self.get_branch(branch_id)
        report = self.acceptance_report(branch_id)
        if not report or not report["passed"]:
            raise ValueError("请先完成该分支的 acceptance 验收")
        defaults = dict(self.describe(branch["task_id"]).get("run_defaults", {}))
        return self.evaluation.submit(branch, config, defaults, dry_run=dry_run)

    def get_run(self, run_id):
        """按 run_id 读运行记录，见 runner.EvaluationRunner.get_run()。"""
        return self.evaluation.get_run(run_id)

    def runs(self):
        """全部运行记录，新的在前，见 runner.EvaluationRunner.runs()。"""
        return self.evaluation.runs()

    def runtime_options(self):
        """评测自带网页的运行选项，见 runner.EvaluationRunner.runtime_options()。"""
        return self.evaluation.runtime_options()

    def trial_names(self, run_id):
        """一次运行的原生试次目录名列表，见 results.trial_names()。"""
        from .results import trial_names

        return trial_names(self.evaluation.run_directory(run_id))

    def read_stream(self, run_id, kind="events", trial=None, offset=0):
        """按字节游标增量读取 launch.log 或某个试次的事件文件，见 results.read_stream()。"""
        from .results import read_stream

        return read_stream(self.evaluation.run_directory(run_id), kind, trial, offset)

    def run_files(self, run_id):
        """一次运行可下载文件的相对路径清单，见 results.files()。"""
        from .results import files

        return files(self.evaluation.run_directory(run_id))

    def run_file(self, run_id, name):
        """返回清单里一个文件的路径，供评测自带的网页提供下载。

        name 不在 run_files() 的清单里时抛 ValueError('文件尚未生成')；网页只按这份清单提供下载。
        """
        if name not in self.run_files(run_id):
            raise ValueError("文件尚未生成")
        return self.evaluation.run_directory(run_id) / name
