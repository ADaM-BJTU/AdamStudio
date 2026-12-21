"""把统一接口接到 Terminal-Bench 2.1 的任务包：题目清单、分支、运行记录和批次产物都经由本模块进出。

上游是 registry.EnvInterface（CLI 与 Studio 后端共用）。
下游是评测目录 <项目根>/benchmarks/terminal-bench-2.1/ 下的三样东西：task-packages/（题包与分支）、Harbor 运行时（跑评测）、output/（运行记录）。
磁盘上一次运行长这样，取的是 RRSI 跑 nginx-request-logging 分支的真实记录：

    output/task-packages/runs/run-20261215T023058-490a0328/
    ├── run.json                                  状态与配置：status、config、results[]、summary
    ├── job-config.json、compose.acp.yaml         交给 Harbor 的作业定义与容器挂载
    ├── launch.log                                后台子进程的全部输出
    ├── task/nginx-request-logging/               从分支复制出来、交给 Harbor 的题目目录
    └── native/nginx-request-logging__RfVwKta/    一个原生试次（trial）：result.json、agent/、verifier/、artifacts/

本模块怎么调用：只读文件的方法（list_tasks、describe、status、results 等）在本进程完成；要执行题包代码的方法经 _call() 起任务包解释器的子进程，
  动作名与 worker.main() 的分派对应：

    compose、preview、update、delete、acceptance、run    service 的同名方法
    materialize → create    get_branch → branch    list_branches → branches（service.branches）
    check → worker.check()    serve → 评测自带的 server.serve()

预期内的拒绝靠子进程的退出码传回（REFUSED）。
运行记录存放在不止一个目录，查找一律经过 RUNS 与 core.runs.locate。
"""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess

from ...core import layout, runs
from ...protocol import BenchmarkAdapter, InterfaceError
from tools.records import identifier, read_json, write_json
from . import artifacts, budgets, guides, profiles
from .spec import TerminalBenchTaskSpec

#: 任务包子进程回传的预期内拒绝：退出码 → 调用方收到的异常。
#: 与 worker.main() 的约定对应：2 参数或当前状态不允许（ValueError、KeyError、其余 OSError），3 资源不存在（FileNotFoundError），
#: 4 已存在（FileExistsError）。
REFUSED = {2: InterfaceError, 3: FileNotFoundError, 4: FileExistsError}


class TerminalBench21Adapter(BenchmarkAdapter):
    """Terminal-Bench 2.1 的适配器：在本进程读清单和记录，把要执行题包代码的动作转给任务包子进程。

    调用方进程（Studio 后端的 env_studio/.venv，
      或 CLI 所用的解释器）里没有题包依赖：题包的生成与验收要用 pandas、numpy、pyarrow 和 tasks/<题目 ID>/ 下的题目模块，它们只在 task-packages/.venv 里有。
    后台评测用的 Harbor 又只装在 config.acp.json 指定的解释器里。
    三套依赖各用各的解释器，所以需要题包代码的动作一律经 _call() 起子进程，本进程与子进程之间只传 JSON。
    """
    benchmark_id = "terminal-bench-2.1"
    label = "Terminal-Bench 2.1"
    # capabilities 是向 CLI 和 Studio 声明的能力名，与 CLI 子命令同名（materialize 对应 CLI 的 create）。
    # Studio 只把同时具备 run、status、branches、acceptance 的评测列为可运行；CLI 只对 check 和 serve 先核对能力再调用。
    # 其余名字对应本类的同名或近名方法（list → list_tasks，branches → list_branches）。
    # 末尾的 "tools" 没有同名方法，也不是子命令，表示 trial_tools() 可用：Studio 的批次结果页据此提供每个试次调用过的工具名。
    capabilities = (
        "list", "describe", "preview", "compose", "materialize", "branches", "update", "delete",
        "acceptance", "run", "status", "check", "serve", "tools",
    )
    # trace_layout 供 core.traces 索引历史试次：(位置模式列表, 轨迹文件名)，位置模式相对于评测的 output/。
    # 五个模式按顺序各对应一种运行目录：
      # runs/*/native                 现行布局 output/runs/<run_id>/native/：经统一接口（含 Studio）提交的运行写在这里
      # task-packages/runs/*/native   评测自带网页提交的运行 output/task-packages/runs/<run_id>/native/，存量记录都在此
      # */runs/*/*/native             批处理 output/<批次>/runs/<分支或用途>/attempt-<序号>/native/
      # */*/native                    原题批跑 output/acp-<UTC 时间>/batch-<序号>/native/
      # */*/*/*/*/native              分组批跑 output/<批次>/<子批次>/<范围>/<题目>/batch-<序号>/native/
    # 题目由试次目录名 <题目 ID 前 32 个字符>__<后缀> 和 result.json 的 task_name 确认（见 core.traces._trials），不依赖上级目录，
      # 所以批处理目录的路径里没有题目 ID 也能索引到。
    trace_layout = (('runs/*/native', 'task-packages/runs/*/native', '*/runs/*/*/native', '*/*/native',
                     '*/*/*/*/*/native'), 'trajectory.json')
    # RUNS 是运行记录可能所在的目录，相对于 output/，
      # 按查找顺序排列：run_root() 依次找 output/runs/<run_id>/run.json 和 output/task-packages/runs/<run_id>/run.json，用第一个存在的。
    # 前者由 adapter._call() 传给子进程的 TB21_PACK_OUTPUT 决定；后者是评测自带网页（serve() 启动，不带这个环境变量）里提交的运行落盘的位置。
    RUNS = ("runs", "task-packages/runs")

    def __init__(self, repo_root):
        """保存项目根与题包目录，并把冻结副本目录初始化为 None。

        repo_root 是项目根；pack_dir 是题包目录。
        frozen 是批次的冻结副本目录，由 snapshot() 设置，None 表示直接使用正式分支（见 live_branches）。
        """
        self.repo_root = repo_root
        self.pack_dir = repo_root / "benchmarks/terminal-bench-2.1/task-packages"
        self.frozen = None

    def _command(self, action, *args):
        """拼出任务包子进程的命令行。

        命令是：<任务包解释器> -B -m env_interface.adapters.terminal_bench.worker <动作> <JSON 参数>。
        参数数组整体序列化成一个 JSON 字符串，作为最后一个参数。
        例：compose('nginx-request-logging',
        {'mode': 'generated', 'suite_v21': 'interaction'}, None) 的最后两个参数是 compose 和
        '["nginx-request-logging", {"mode": "generated", "suite_v21": "interaction"}, null]'。
        任务包解释器不存在时抛 InterfaceError。
        """
        python = self.pack_dir / ".venv/bin/python"
        if not python.is_file():
            raise InterfaceError(f"未找到 Terminal-Bench 任务包解释器：{python}")
        return [str(python), "-B", "-m", "env_interface.adapters.terminal_bench.worker",
                action, json.dumps(args)]

    def _call(self, action, *args, slot=0):
        """在任务包解释器的子进程里执行一个动作，返回子进程打印的 JSON；被拒绝时抛出对应的异常。

        位置信息不经参数，而由三个环境变量交给子进程：TB21_PACK_OUTPUT 是评测的 output/，运行记录写在它下面；
        TB21_STUDIO_SLOT 是并发槽位，只有 run 用到（见 runner.EvaluationRunner.execute）；TB21_PACK_BRANCHES 是分支目录，
          只在 self.frozen 有值时设置，子进程于是读写冻结副本而不是正式分支。

        例：_call('branches', 'nginx-request-logging') 返回一个列表，每项形如
        {'branch_id': 'nginx-request-logging-medium-v1-original', 'task_id': 'nginx-request-logging',
         'params': {'mode': 'original', 'rate_scope': 'site'}, 'changes': {}, 'accepted': None, ...}。

        退出码约定与 worker.main() 对应（表见 REFUSED）：2 抛 InterfaceError，3 抛 FileNotFoundError，4 抛 FileExistsError，
          消息都是子进程写到 stderr 的一行原因。
        例：get_branch('no-such-branch') 抛的是 FileNotFoundError，
          消息是 "[Errno 2] No such file or directory: '<题包>/branches/no-such-branch/branch.json'"。
        """
        # 输出目录、冻结副本和并发槽位都通过环境变量交给任务包子进程，正式分支目录不受影响。
        env = dict(os.environ, TB21_PACK_OUTPUT=str(self.output), TB21_STUDIO_SLOT=str(slot))
        if self.frozen:
            env["TB21_PACK_BRANCHES"] = str(self.frozen)
        result = subprocess.run(self._command(action, *args), cwd=self.repo_root, capture_output=True,
                                encoding="utf-8", env=env)
        # 退出码 2、3、4 是子进程主动拒绝：stderr 只有一行原因，按 REFUSED 换成调用方能分别捕获的异常类型。
        # 其余退出码（包括被信号终止时的负数）是意外失败，统一抛 InterfaceError，消息原样取 stderr，为空时取 stdout。
        kind = REFUSED.get(result.returncode)
        if kind:
            raise kind(result.stderr.strip())
        if result.returncode:
            raise InterfaceError((result.stderr or result.stdout).strip())
        return json.loads(result.stdout)

    def _tag(self, data):
        """在返回的字典上加 benchmark 字段（值是 benchmark_id），让跨评测的调用方认出记录来自哪个评测。"""
        return {"benchmark": self.benchmark_id, **data}

    @property
    def live_branches(self):
        """正式分支的目录：环境变量 TB21_PACK_BRANCHES 指定的目录，没有设置时是 <题包>/branches/。

        与题包网页、批处理脚本共用这个环境变量（task_framework.paths.BRANCHES 读的是同一个）。
        """
        return Path(os.environ.get("TB21_PACK_BRANCHES", self.pack_dir / "branches"))

    @property
    def branches_dir(self):
        """本适配器当前读写的分支目录：有冻结副本时是冻结副本，否则是正式分支目录。"""
        return self.frozen or self.live_branches

    @property
    def output(self):
        """评测的 output/（<项目根>/benchmarks/terminal-bench-2.1/output）解析后的绝对路径。"""
        return layout.output_dir(self.repo_root, self.benchmark_id).resolve()

    def list_tasks(self):
        """全部题包的摘要，在本进程逐个读取 tasks/<题目 ID>/manifest.json，按题目 ID 排序。

        layers 是清单里出现过的层：各维度自身的 layer，加上 TerminalBenchDimension.option_layers 里列出的层。
        例：nginx-request-logging 一项是 {'benchmark': 'terminal-bench-2.1', 'task_id': 'nginx-request-logging', 'title': 'Nginx 请求日志与限流', 'description': '在同一速率和突发额度下切换限流作用范围。'
        , 'layers': ['feedback', 'initial_state', 'interaction'], 'parameter_count': 6}。
        """
        rows = []
        for path in sorted((self.pack_dir / "tasks").glob("*/manifest.json")):
            spec = self.load_spec(path.parent.name)
            layers = {dim.layer for dim in spec.parameters}
            for dim in spec.parameters:
                for option_layers in dim.option_layers.values():
                    layers.update(option_layers)
            rows.append(self._tag(dict(task_id=spec.id, title=spec.title, description=spec.description,
                                       layers=sorted(layers), parameter_count=len(spec.parameters))))
        return rows

    def describe(self, task_id):
        """一道题的 manifest.json 原文，附上 benchmark 字段和 native_run（原题 task.toml 的 agent 段）。

        例：describe('nginx-request-logging') 比清单多两项：'benchmark': 'terminal-bench-2.1' 和 'native_run': {'timeout_sec': 900.0}。
        Studio 规划批次预算时把它作为 resolve_budget 的清单参数。
        题目不存在时抛 FileNotFoundError。
        """
        data = read_json(self.pack_dir / "tasks" / identifier(task_id) / "manifest.json")
        data["native_run"] = budgets.native_run(task_id)
        return self._tag(data)

    def load_spec(self, task_id):
        """把 describe() 的结果校验成 TerminalBenchTaskSpec（见 spec.py），保留本评测的扩展字段。"""
        return TerminalBenchTaskSpec.model_validate(self.describe(task_id))

    def compose(self, task_id, selection=None, *, parent_branch_id=None):
        """校验参数组合并按四层归类（不写磁盘），返回 service.compose() 的结果加 benchmark 字段。

        例：compose('nginx-request-logging', {'mode': 'generated', 'suite_v21': 'interaction'}) 返回的 layers 里，
          initial_state 是 mode='generated' 加三个值为 'legacy' 的 suite_v11、suite_v12、suite_v2，
          interaction 是 {'suite_v21': 'interaction'}，feedback 是 {'rate_scope': 'site'}，agent 是 {}；
        其余字段是 task_id、params、changes、comparability。
        selection 为 None 时按清单默认值（原题）组合。
        """
        return self._tag(self._call("compose", task_id, selection, parent_branch_id))

    def preview(self, task_id, selection=None):
        """在 compose() 的结果上追加最终题面正文 instruction（不写磁盘）。

        例：preview('nginx-request-logging', {'mode': 'generated', 'suite_v21': 'interaction'}) 比 compose 多一项 instruction，
          共 2620 个字符：原题题面在前，V2.1 交互分支的补充要求和 Stage submission 提交说明在后。
        """
        return self._tag(self._call("preview", task_id, selection))

    def materialize(self, task_id, selection=None, name=None, experiment=None, parent_branch_id=None, recipe=None):
        """生成一个分支目录并写 branch.json，返回分支记录（worker 动作名是 create）。

        例：original_branch() 用 materialize(task_id, {'mode': 'original'}, name='studio-original', recipe={'native_original': True}) 物化原题对照分支，
          branch_id 是 '<task_id>-studio-original'。
        同名分支已存在时子进程以退出码 4 结束，这里抛 FileExistsError。
        """
        return self._tag(self._call("create", task_id, selection, name, experiment, parent_branch_id, recipe))

    def list_branches(self, task_id=None):
        """分支摘要列表，可按 task_id 过滤，每项带 benchmark 字段；accepted 是验收结果，未验收时为 None。

        例：list_branches('nginx-request-logging') 的第一项是 {'benchmark': 'terminal-bench-2.1', 'branch_id': 'nginx-request-logging-medium-v1-original', 'task_id': 'nginx-request-logging', 'params': {'mode': 'original', 'rate_scope': 'site'}, 'changes': {}, 'accepted': None, ...}。
        """
        # 首次检出没有本地分支，也不需要为了读空列表启动评测专用解释器。
        if not self.branches_dir.is_dir():
            return []
        return [self._tag(row) for row in self._call("branches", task_id)]

    def get_branch(self, branch_id):
        """读取一个分支的 branch.json 原文（worker 动作名是 branch），不加 benchmark 字段。

        例：get_branch('nginx-request-logging-hard-suite-v2.1-interaction') 的 params 是
        {'mode': 'generated', 'suite_v21': 'interaction'}，另有 task_id、experiment、facts、instruction、path 等
        字段。分支不存在时抛 FileNotFoundError。
        """
        return self._call("branch", branch_id)

    @property
    def service(self):
        """按预设更新分支时，registry.EnvInterface.update() 用它取旧分支的记录；这里直接返回自身。

        registry 先经 service.get_branch(branch_id) 查到旧分支的 task_id，才能把预设展开成参数再调用 update()。
        """
        return self

    def update(self, branch_id, selection=None, *, replace=False, experiment=None, recipe=None):
        """从只读原题干净重建并替换已有分支（worker 动作名 update），返回新的分支记录。

        replace=False 时在旧参数上叠加 selection，replace=True 时只用 selection；experiment 和 recipe 为 None 时沿用旧记录的值。
        重建会替换整个分支目录，旧的 acceptance.json 随之消失，要重新验收才能提交运行。
        """
        return self._tag(self._call("update", branch_id, selection, replace, experiment, recipe))

    def delete(self, branch_id):
        """删除分支目录，返回 {'branch_id', 'deleted': True, 'path'}；分支不存在时抛 FileNotFoundError。"""
        return self._tag(self._call("delete", branch_id))

    def acceptance(self, branch_id):
        """运行分支验收，把报告写进分支目录的 acceptance.json 并返回（带 benchmark 字段）。

        报告形如 {'branch_id': ..., 'passed': True, 'method': 'hard-suite-v2.1 container scoring', 'checks': [...], 'checked_at': ...}。
        run() 只接受 passed 为 True 的最新报告。
        """
        return self._tag(self._call("acceptance", branch_id))

    def run(self, branch_id, config=None, *, slot=0):
        """提交一次评测（worker 动作名 run），返回刚写好的运行记录：真正提交时状态是 queued，dry_run 时是 planned。

        config 可写 harness、model、repeats、四个预算参数、dry_run，以及该框架的固定参数，校验见 runner.EvaluationRunner.submit()。
        dry_run=True 时只写运行记录和将要执行的命令，
          不起子进程：返回的记录里 command 是 [<Harbor 解释器>, '-B', '-m', 'env_interface.adapters.terminal_bench.worker', 'execute', '["<run_id>"]']。
        分支未验收时抛 InterfaceError（子进程退出码 2）。
        slot 是 Studio 的并发槽位。
        """
        return self._tag(self._call("run", branch_id, config, slot=slot))

    def status(self, run_id):
        """读取 run.json 并加上 benchmark 字段；记录无论在现行目录还是封存目录里都能读到。

        例：status('run-20261215T023058-490a0328') 的 status 是 'completed'，summary 是
        {'attempted': 1, 'requested': 1, 'passed': 0, 'scored': 1, 'pass_rate': 0.0, 'errors': 1}。
        run_id 不存在时抛 FileNotFoundError。
        """
        return self._tag(runs.status(self.run_root(run_id).parent, run_id))

    def run_root(self, run_id):
        """一次运行的目录：记录、轨迹、工具与产物都从这里读取。

        按 RUNS 的顺序取第一个含 run.json 的目录。
        例：run_root('run-20261215T023058-490a0328') 是 <项目根>/benchmarks/terminal-bench-2.1/output/task-packages/runs/run-20261215T023058-490a0328。
        """
        return runs.locate([self.output / name for name in self.RUNS], run_id)

    def run_profiles(self):
        """本评测的运行声明（三个执行框架各自的模型、预算与凭据），内容见 profiles.profiles()。"""
        return profiles.profiles()

    def results(self, run_id):
        """一次运行的试次列表，只含可公开的字段（core.runs.PUBLIC_FIELDS）并附 passed。

        例：run-20261215T023058-490a0328 的唯一试次返回 {'trial': 'nginx-request-logging__RfVwKta', 'reward': 0.0, 'error': 'AgentTimeoutError', 'steps': 32, 'tool_calls': 35, 'input_tokens': 601763, 'output_tokens': 32062, 'receipts': [...], 'tests': {数值项}, 'started_at': ..., 'finished_at': ..., 'passed': False}。
        error_message、cache_tokens、audit、codex_diagnostics 不在返回里。
        """
        rows = runs.trials(self.status(run_id))
        for row in rows:
            # 到达答题时限是一次失败的尝试，即使评分器给了分。
            # 不强制的话 core.runs.passed() 因为试次带 error 而返回 None，Studio 的批次执行器会把这次运行记成评分不完整的异常；超时是预算之内的结局，应按未通过计。
            if row["error"] == "AgentTimeoutError":
                row["passed"] = False
        return rows

    def suites(self):
        """评测发布的只读题集：[{'id': 'RSI-TB21-v1', 'benchmark': 'terminal-bench-2.1', 'pairs': [...]}]。"""
        # 题集要整套可用才列出；不把缺分支的题集悄悄缩成一个子集。
        return [suite for suite in guides.suites()
                if all((self.branches_dir / identifier(pair["branch"]) / "branch.json").is_file() for pair in suite["pairs"])]

    def guides(self):
        """已登记题集与活跃分支的说明，按发布顺序排列，每项的字段见 guides.catalog()。"""
        return list(guides.catalog(self.branches_dir).values())

    def instructions(self, branch_id):
        """分支实际发布的题面（variant）和原题题面（original），在本进程直接读文件，返回 {'original', 'variant'}。

        例：对 nginx-request-logging-hard-suite-v2.1-interaction，两段正文分别是 1882 和 2620 个字符。
        两个文件都拒绝符号链接和越出各自根目录的路径（抛 InterfaceError('题面不可用')）：题面原文会经接口返回给调用方，而分支目录由题包代码生成，不能让一个链接把别处的文件当作题面送出去。
        """
        # 只提供已发布的公开题面文件；测试、隐藏更新和解答不在此列。
        task = identifier(self.get_branch(branch_id)["task_id"])
        original = budgets.BENCH / "datasets/tasks" / task / "instruction.md"
        variant = self.branches_dir / branch_id / "instruction.md"
        for path, root in [(original, budgets.BENCH / "datasets/tasks"), (variant, self.branches_dir)]:
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise InterfaceError("题面不可用")
        return {"original": original.read_text(encoding="utf-8"), "variant": variant.read_text(encoding="utf-8")}

    def snapshot(self, root):
        """返回绑定到冻结副本目录 root 的适配器副本；副本里的分支不随之后的编辑变化。

        Studio 的批次执行器在每道题开始时调用它，root 是 output/batches/<batch_id>/branches。
        副本由 copy.copy 浅复制而来，只有 frozen 不同：之后的 freeze()、run()、guides() 都落在副本上，正式分支不受影响。
        root 不存在时创建。
        """
        view = copy.copy(self)
        view.frozen = Path(root)
        view.frozen.mkdir(parents=True, exist_ok=True)
        return view

    def freeze(self, branch_id):
        """把正式分支复制进冻结副本，返回副本里的分支记录，其 path 改写为副本目录。

        没有冻结副本时（self.frozen 为 None）直接返回已有记录。
        复制前检查分支里没有任何符号链接（抛 InterfaceError('分支包含外部链接')）：copytree 默认跟随链接复制内容，链接指向分支之外时，外部文件会被带进副本。
        副本里已有同名分支时先删掉再复制，重新冻结得到的是正式分支的当前内容。
        复制后核对记录里的 branch_id 与目录名一致，并确认时限与原题相同（check_limits）。
        """
        if self.frozen is None:
            return super().freeze(branch_id)
        source = self.live_branches / identifier(branch_id)
        target = self.frozen / branch_id
        if source.is_symlink() or any(path.is_symlink() for path in source.rglob("*")):
            raise InterfaceError("分支包含外部链接")
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)
        record = read_json(target / "branch.json")
        if record["branch_id"] != branch_id:
            raise InterfaceError("分支目录与记录不一致")
        record["path"] = str(target)
        write_json(target / "branch.json", record)
        self.check_limits(target, record["task_id"])
        return record

    def original_branch(self, task_id):
        """物化原题对照分支并返回 branch_id；Studio 批次里 kind 为 original 的题用它来运行。

        对照分支用参数 {'mode': 'original'} 和 recipe {'native_original': True} 物化，名字固定为 studio-original，
          所以 branch_id 是 '<task_id>-studio-original'，同名分支已存在时抛 FileExistsError。
        runner._prepare_job() 见到 recipe 里的 native_original 后不复制分支文件，改为暂存 datasets/tasks/ 下的原题。
        """
        record = self.materialize(task_id, {"mode": "original"}, name="studio-original",
                                  recipe={"native_original": True})
        if record["branch_id"] != f"{task_id}-studio-original" or record["params"]["mode"] != "original":
            raise InterfaceError("原题物化结果异常")
        self.check_limits(self.branches_dir / record["branch_id"], task_id)
        return record["branch_id"]

    @staticmethod
    def check_limits(branch, task_id):
        """分支与原题的三个时限（构建、答题、评分，取自各自的 task.toml）必须相同，否则抛 InterfaceError。

        时限是对照实验的条件，分支比原题多或少都会让通过率不可比，所以冻结分支和物化原题对照分支时都检查。
        例：nginx-request-logging 的原题和它的 V2.1 交互分支，budgets.limits() 都是 (600.0, 900.0, 900.0)。
        """
        if budgets.limits(branch) != budgets.limits(budgets.BENCH / "datasets/tasks" / identifier(task_id)):
            raise InterfaceError("题目时限与原题不一致")

    def trial_tools(self, run_id, trial):
        """批次结果页用：一个试次按发生顺序调用过的工具名列表，见 artifacts.tools()。"""
        return artifacts.tools(self.run_root(run_id), trial)

    def trial_transcript(self, run_id, trial):
        """一个试次的完整轨迹（句子序列），给助手读全轨用，见 artifacts.transcript()。"""
        return artifacts.transcript(self.run_root(run_id), trial)

    def trial_artifacts(self, run_id, trial):
        """批次详情页用：一个试次的产物文件名与启动问题，见 artifacts.details()。"""
        return artifacts.details(self.run_root(run_id), self.repo_root, trial)

    def check(self, task_id):
        """检查一道题的运行前提（worker 动作名 check）：题目镜像是否已缓存、题包的数据依赖能否导入。

        返回 {'task_id', 'image', 'image_cached', 'pandas', 'pyarrow', 'acp_python'}，详见 worker.check()。
        """
        return self._tag(self._call("check", task_id))

    def serve(self, host, port):
        """启动评测自带的题包网页服务，阻塞到服务退出，返回子进程退出码。

        与其他动作不同：不捕获输出，网页服务的日志直接写到当前终端；host 与 port 原样交给 server.serve()。
        """
        return subprocess.call(self._command("serve", host, port), cwd=self.repo_root)
