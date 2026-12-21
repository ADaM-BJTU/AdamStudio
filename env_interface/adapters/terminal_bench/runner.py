"""提交并执行 Terminal-Bench 的一次评测：写运行记录，用评测自己的 Harbor 解释器在后台跑 Harbor，汇总评分。

上游是 worker：run 动作经 service.TerminalBenchService.run() 调用 submit()，execute 动作直接调用 execute()。
下游是 Harbor（harbor.job.Job）和评测目录下的辅助脚本 run-acp.py。
一次运行在磁盘上的产物（真实的 RRSI 运行，位于 output/task-packages/runs/run-20261215T023058-490a0328/）：

    ├── run.json                 运行记录：config 是生效参数，results 是 collect_results() 汇总的试次，summary 是计数
    ├── job-config.json          交给 Harbor 的作业定义，由 _prepare_job() 写出
    ├── compose.acp.yaml         题目容器的挂载，由 run-acp.py 的 render_compose() 渲染
    ├── launch.log               后台子进程的 stdout 与 stderr，最后一行是最终的运行记录
    ├── task/<题目 ID>/          交给 Harbor 的题目目录：从分支复制，或暂存的原题
    └── native/                  Harbor 的作业目录：每个原生试次一个子目录，另有 config.json、job.log、result.json

状态记在 run.json 的 status 里，全部经 core.runs 写入：

    queued ──▶ preparing ──▶ running ──▶ completed
       │            └────────┴─────────▶ error（准备或执行抛异常）
       └──▶ planned（dry_run：只记下将要执行的命令，不起子进程）

按执行框架（harness）分叉的地方有三处，
  都依据运行记录的 harness 字段：Codex ACP 要先在宿主机启动请求中继（codex_relay.py）；submit() 要求 Codex ACP 关闭上下文压缩；_prepare_job() 为三个框架各生成智能体配置，
  Codex ACP 另外挂载 MCP 服务和中继套接字。
"""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shutil
import traceback

from ...core import runs as native_runs
from ...spec.runs import LABELS, resolve_budget
from tools.machine_config import load_json
from tools.records import identifier, now, read_json, write_json

from harnesses.rrsi import launch as rrsi
from harnesses.rrsi import profile as rrsi_registry

from . import budgets, profiles
from .results import collect_results, record_metrics
from task_framework.paths import BENCH, BRANCHES, PROJECT, ROOT, STORE


class EvaluationRunner:
    """一次评测的提交者与执行者。

    output 是评测的输出根目录（运行记录在它下面的 runs/<run_id>/），branches 是分支目录（正式分支，或批次的冻结副本）。
    两个解释器：submit() 在任务包解释器里运行，只写记录、起子进程；execute() 在 submit() 起的子进程里运行，用的是 config.acp.json 的 harbor_python 指定的解释器，
      只有那里装了 Harbor。
    """

    def __init__(self, output=STORE, branches=BRANCHES):
        """保存输出根目录与分支目录，不传时取环境变量指定的默认位置。

        默认值是 task_framework.paths 的 STORE 与 BRANCHES，
          两者分别读环境变量 TB21_PACK_OUTPUT、TB21_PACK_BRANCHES（见 adapter._call() 和 submit() 传给子进程的值）。
        """
        self.output = output
        self.branches = branches

    @staticmethod
    def runtime_options():
        """评测自带的题包网页用的运行选项（网页的 /api/options 读取），不是统一接口的运行声明。

        返回 {'harness': 'deepseek-harness', 'models': <config.acp.json 的 deepseek.models>, 'harnesses': {...}, 'defaults': {'repeats': 1, 'output_tokens': <deepseek.output_tokens>}, 'concurrency': 1, 'api_version': 'env-interface-v1'}。
        harnesses 给三个框架各列模型，Codex ACP 一项附预算默认值并把 compaction 固定为 False。
        统一接口和 Studio 用的是 profiles.profiles()。
        """
        from tb21_acp.config import load_settings

        settings = load_settings()
        deepseek = settings["deepseek"]
        codex = settings["codex"]
        codex_defaults = budgets.policy("codex", codex["model"], settings)["defaults"]
        return {
            "harness": "deepseek-harness", "models": deepseek["models"],
            "harnesses": {
                "deepseek-harness": {"models": deepseek["models"]},
                "rrsi-terminus2": {"models": list(rrsi_registry.MODELS), "versions": rrsi_registry.versions()},
                "codex-acp": {
                    "models": [codex["model"]],
                    **codex_defaults,
                    "compaction": False,
                },
            },
            "defaults": {"repeats": 1,
                         "output_tokens": deepseek["output_tokens"]},
            "concurrency": 1,
            "api_version": "env-interface-v1",
        }

    def run_directory(self, run_id):
        """一次运行的目录 output/runs/<run_id>/。

        run_id 先经 identifier() 校验，带路径分隔符时抛 ValueError。
        """
        return self.output / "runs" / identifier(run_id)

    def get_run(self, run_id):
        """读 output/runs/<run_id>/run.json。

        只在当前输出目录里找，不查封存目录；adapter.status() 两处都查。
        """
        return native_runs.status(self.output / "runs", run_id)

    def runs(self):
        """output/runs/ 下全部运行记录，新的在前。"""
        return [
            read_json(path)
            for path in sorted((self.output / "runs").glob("*/run.json"), reverse=True)
        ]

    def submit(self, branch, config=None, task_defaults=None, *, dry_run=False):
        """按运行声明校验参数、解析预算，写运行记录并返回它；dry_run 时到此为止，否则起后台子进程。

        参数：branch 是分支的 branch.json 记录；config 是调用方给的运行参数；task_defaults 是题包清单的 run_defaults，不为 None 时写进清单参与预算解析。

        校验分三步，任何一步不过都抛 ValueError（worker 把它变成退出码 2）：
        1. 执行框架与参数名。
           config 的 harness 必须是 profiles.profile() 认得的标识，没给时用 profiles.DEFAULT；
           model 必须属于该框架，没给时用该框架的第一个模型。
           接受的参数名只有 harness、model、repeats、该框架的固定参数（profile.defaults 的键）和四个预算参数（spec.runs.LABELS），其余一律拒绝。
           例：对 DeepSeek Harness 传 {'compaction': False} 报 "未知运行参数：compaction"；
        2. 预算。
           resolve_budget() 按"自定义 > 题目包 run_defaults > 原题 native_run > 策略默认"逐项定值，自定义值越界直接报错。
           例：nginx-request-logging 用 RRSI · Terminus-2 的 glm-5.3-flash-workbuddy、
           不传预算时，resolved['values'] 是 {'timeout_sec': 900, 'output_tokens': 32768, 'context_window': 131072,
           'reasoning_effort': 'high'}，resolved['sources'] 是 {'timeout_sec': '题目包', 'output_tokens': '项目配置',
           'context_window': '项目配置', 'reasoning_effort': '模型配置'}；
        3. 两条框架专属规则：repeats 是 1 到 20 的整数；Codex ACP 的 compaction 必须是 False。

        RRSI 的版本参数在第 1 步展开：harness_revision 可以只写 commit 前缀，按前缀唯一匹配到登记过的版本后，记录里写完整 commit，
          版本快照（commit、tree、label、sha256）存进记录的 snapshot 字段。

        通过后由 core.runs.create_run() 写 output/runs/<run_id>/run.json：状态 queued，
          带 config、task_id、params、experiment、harness。
        dry_run 时改记状态 planned 和将要执行的 command；否则 core.runs.submit() 用 harbor_python 起子进程运行 worker 的 execute 动作，
          输出写 launch.log。
        返回的是提交时的记录。
        """
        supplied = dict(config or {})
        # 没指定框架时用默认框架（deepseek-harness），没指定模型时用该框架声明的第一个模型。
        profile = profiles.profile(supplied["harness"]) if "harness" in supplied else profiles.profile(profiles.DEFAULT)
        model = profile.model(supplied["model"]) if "model" in supplied else profile.models[0]
        defaults = dict(harness=profile.harness, model=model.id, repeats=1, **profile.defaults)
        version = None
        # 版本参数先从 supplied 里取出并展开成完整 commit，它因此不出现在下面的未知参数检查里。
        if profile.versions:
            version = profile.version(supplied.pop(profile.versions.key, profile.versions.baseline))
            defaults[profile.versions.key] = version.commit
        # 允许的参数名 = 框架固定项（harness、model、repeats，加 profile.defaults 的键）+ 四个预算参数（LABELS）。
        # dry_run 已由 service.run() 取走，不会走到这里。
        unknown = set(supplied) - defaults.keys() - LABELS.keys()
        if unknown:
            raise ValueError('未知运行参数：' + ', '.join(sorted(unknown)))
        # 清单补上两项供 resolve_budget() 使用：native_run 是原题 task.toml 的 agent 段（时限的回落值与上限），
          # run_defaults 是题包声明的默认预算；service.run() 传来的就是同一份清单里的这一项。
        task_id = identifier(branch['task_id'])
        manifest = read_json(ROOT / 'tasks' / task_id / 'manifest.json')
        manifest['native_run'] = budgets.native_run(task_id)
        if task_defaults is not None:
            manifest['run_defaults'] = task_defaults
        resolved = resolve_budget(model.budget, manifest, supplied)
        # 合并顺序：框架默认 < 题目包默认 < 调用方给出的 < 解析后的预算。
        # 最后一项覆盖前面的同名预算参数，所以记录里的预算总是经过上限检查的值。
        config = {**defaults, **(task_defaults or {}), **supplied, **resolved['values']}
        # 上限 20 与 profiles 里声明的 max_repeats 一致。
        # 用 type(...) is int 而不是 isinstance，是为了把 True 排除在外（bool 是 int 的子类）。
        if type(config['repeats']) is not int or not 1 <= config['repeats'] <= 20:
            raise ValueError('重复次数应为 1 至 20 之间的整数')
        # 上下文预算按每次请求的完整输入计数（容器内的 codex_budget.py 会拒绝压缩请求），所以 Terminal-Bench 的 Codex 运行一律关闭压缩。
        # compaction 缺省取 profiles 里的 False，显式传 True 在这里拒绝。
        if profile.harness == 'codex-acp' and config['compaction'] is not False:
            raise ValueError('Terminal-Bench Codex ACP 运行关闭上下文压缩')

        # Harbor 装在评测自己的解释器里（config.acp.json 的 harbor_python，相对评测目录），任务包解释器导入不了它。
        settings = load_json(BENCH / "config.acp.json")
        python = os.path.abspath(BENCH / settings["harbor_python"])
        metadata = {key: branch[key] for key in ("task_id", "params", "experiment")}
        # 提交时的版本快照随记录保存；执行时 harnesses/rrsi/launch.py 的 agent_config() 核对它与登记信息一致。
        if version is not None:
            metadata['snapshot'] = version.model_dump()
        directory, record = native_runs.create_run(
            self.output / "runs", branch["branch_id"], config, results=[],
            harness=config["harness"], **metadata,
        )
        # execute 子进程用默认参数构造 EvaluationRunner，它的 output 与 branches 取自这两个环境变量。
        # 这里显式传入，子进程才与提交时的目录一致：Studio 批次下 branches 是冻结副本，不是正式分支目录。
        env = dict(os.environ, TB21_PACK_OUTPUT=str(self.output.resolve()),
                   TB21_PACK_BRANCHES=str(self.branches.resolve()))
        command = [python, "-B", "-m", "env_interface.adapters.terminal_bench.worker",
                   "execute", json.dumps([record["run_id"]])]
        # dry_run 不起子进程：记录直接进入终态 planned，command 留给调用方查看将要执行什么。
        if dry_run:
            return native_runs.finish(directory, record, "planned", command=command)
        return native_runs.submit(directory, record, command, PROJECT, env=env)

    def execute(self, run_id):
        """后台入口：拿到槽位锁后依次准备题目、运行 Harbor、写入最终状态。
        结果写进 run.json，本函数没有返回值。

        1. 等锁。
           按环境变量 TB21_STUDIO_SLOT 取槽位（0 到 3，越界抛 ValueError），对 output/ 下的锁文件加排它锁。
           没拿到锁的运行停在 queued；拿到后写 status='preparing'、pid、started_at；
        2. 准备。
           _prepare_job() 写出 job-config.json；Codex ACP 先启动请求中继。
           准备完成后写 status='running'；
        3. 执行。
           asyncio.run(_execute_job(config)) 跑 Harbor。
           正常结束写 status='completed'；准备或执行抛出异常时写 status='error' 和 error='<异常类型>: <消息>'。
           completed 只表示 Harbor 跑完了，各试次的得分与异常在 results 里；
        4. 收尾（finally，无论成败）。
           collect_results() 汇总 results，算出 summary，经 core.runs.finish() 写入 finished_at，把最终记录打印到 stdout（进入 launch.log），
             record_metrics() 为每个试次写出效率指标（metrics.json），关闭请求中继。

        例：批次 batch-20261214T114354-46290472 的一道题在 case-007.json 里留下的状态序列是 checking → accepted → queued → preparing → running → completed，
          时间从 12:04:42 到 12:16:00（UTC）。

        状态只在 except 和 finally 里收尾：进程被 SIGKILL 或机器重启时收尾不会执行，记录会停在 preparing 或 running，锁则随进程退出自动释放。
        """
        import fcntl

        directory = self.run_directory(run_id)
        record = self.get_run(run_id)
        # 槽位来自 adapter._call() 传入的 TB21_STUDIO_SLOT：CLI 和评测自带的网页不传，按 0 处理；Studio 的批次执行器给每个并发进程一个槽位，
          # 上限 4 与 profiles 声明的 max_concurrency 一致。
        slot = int(os.environ.get('TB21_STUDIO_SLOT', 0))
        if slot not in range(4):
            raise ValueError('无效的评测槽位')
        # 槽位 0 与所有不带槽位的调用共用 evaluation.lock；槽位 1 起各用自己的锁文件。
        lock_name = f'evaluation-{slot}.lock' if slot else 'evaluation.lock'
        # flock 绑在打开的文件上，进程退出时由内核释放，所以子进程异常终止也不会把锁留在手里。
        # 以 'w' 打开会清空文件，锁文件本身不保存内容。
        with (self.output / lock_name).open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # pid 写进记录，Studio 的批次执行器靠它判断评测进程是否还活着。
            record.update(status="preparing", pid=os.getpid(), started_at=now())
            write_json(directory / "run.json", record)
            relay = None
            try:
                profile = profiles.profile(record["harness"])
                # Codex 的模型请求不直连网关：宿主机先起一个中继（codex_relay.py），容器里的请求经 Unix 套接字转到它，
                  # 再由它经下载代理转到 config.acp.json 里 codex.base_url 指向的地址。
                if profile.harness == "codex-acp":
                    from tb21_acp.config import load_settings
                    from .codex_relay import CodexResponsesRelay

                    settings = load_settings()
                    codex = settings["codex"]
                    # 中继与容器用同一把密钥：它用这个密钥校验容器端请求的 Authorization，也用它向上游认证。
                    name = profile.credentials[0]
                    api_key = os.environ.get(name)
                    if not api_key:
                        raise ValueError(f"缺少 {name}")
                    # 套接字放在评测 Docker 配置目录的 socket/ 下，名字取 run_id 的末 12 位（例：
                    # run-20261213T033809-e2da6fcd 对应 tb21-809-e2da6fcd.sock），同机并发的运行互不冲突。
                    socket_dir = Path(settings["docker_config"]) / "socket"
                    socket_dir.mkdir(parents=True, exist_ok=True)
                    socket_path = socket_dir / (
                        "tb21-" + identifier(record["run_id"])[-12:] + ".sock")
                    relay = CodexResponsesRelay(
                        socket_path, api_key=api_key, base_url=codex["base_url"],
                        proxy_url=settings["host_download_proxy"],
                        event_log=directory / "codex-relay.jsonl",
                    ).start()
                    # _prepare_job() 把这个套接字挂进容器。
                    self._codex_socket_path = str(socket_path)
                # 作业准备完才进入 running：拉起 Harbor 之前的失败都算准备阶段的错误。
                config = self._prepare_job(directory, record)
                record["status"] = "running"
                write_json(directory / "run.json", record)
                asyncio.run(_execute_job(config))
                record["status"] = "completed"
            except Exception as exc:
                # 只记异常类型和消息；完整堆栈打到 stderr，随 launch.log 保留。
                record.update(status="error", error=f"{type(exc).__name__}: {exc}")
                traceback.print_exc()
            finally:
                try:
                    record["results"] = collect_results(directory)
                except (OSError, ValueError) as exc:
                    # 汇总失败不影响已写出的试次文件，但这次运行不能再当作正常完成。
                    record.update(status="error", error=f"结果汇总失败：{exc}")
                    traceback.print_exc()
                # 效率指标在写完成状态之前写：评测中心看到 completed 时 metrics.json 已经在了。写不出来的试次只在 launch.log 里留一行。
                record_metrics(directory)
                # summary 的口径：attempted 是留下的试次数，requested 是要求的重复次数，scored 是拿到分数的试次数，pass_rate 只在已评分的试次上算，没有已评分的试次时为 None。
                results = record["results"]
                scored = sum(item["reward"] is not None for item in results)
                passed = sum(item["reward"] == 1 for item in results)
                errors = sum(bool(item["error"]) or item["reward"] is None for item in results)
                # errors 取运行级错误数与试次级错误数中较大的：准备阶段就失败时没有试次，errors 仍记 1。
                # 例：run-20261212T133630-dc43a15f 因镜像未缓存失败，
                  # summary 是 {'attempted': 0, 'requested': 1, 'passed': 0, 'scored': 0, 'pass_rate': None, 'errors': 1}。
                record["summary"] = {
                    "attempted": len(results), "requested": record["config"]["repeats"],
                    "passed": passed, "scored": scored, "pass_rate": passed / scored if scored else None,
                    "errors": max(int(record["status"] == "error"), errors),
                }
                # finish() 写入 finished_at 和最终状态，之后 Studio 把这次运行视为已结束。
                native_runs.finish(directory, record, record["status"])
                print(json.dumps(record, ensure_ascii=False), flush=True)
                # 中继随运行关闭：停线程、关服务器、删除套接字文件。
                if relay is not None:
                    relay.close()
                    self._codex_socket_path = None

    def _prepare_job(self, directory, record):
        """为一次运行生成 Harbor 作业，写出 job-config.json 和 compose.acp.yaml，返回作业字典。

        directory 是运行目录，record 是运行记录（用到 config、harness、task_id、branch_id、snapshot）。
        步骤：
        1. 读 config.acp.json，把重复次数写进 attempts、模型写进 model，把下载策略与 Docker 连接放进本进程环境；
           DeepSeek Harness 在这里把声明过的凭据复制到作业模板引用的变量名下；
        2. 准备题目目录 task/<题目 ID>/。
           普通分支从分支目录复制 task.toml、instruction.md、tests/、environment/；
           原题对照分支（branch.json 的 recipe.native_original 为 True）改用评测的 prepare-tuna-sources.py 暂存 datasets/tasks/ 下的原题；
        3. 按执行框架生成智能体配置，渲染容器挂载；Codex ACP 追加挂载 terminal_mcp.py 和中继套接字；
        4. 写入输入上传、环境探测、两阶段提交、产物清单、答题时限和评分器环境，最后确认题目镜像已缓存。
        """
        from tb21_acp.config import (
            codex_agent_config, deepseek_agent_config, execution_env, job_config, load_settings,
        )

        settings = load_settings()
        config = record["config"]
        # job_config() 从 attempts 与 workers 读 Harbor 的 n_attempts 和 n_concurrent_trials：重复次数即尝试数，同一时间只跑一个试次。
        settings.update(workers=1, attempts=config["repeats"], model=config["model"])
        # execution_env() 把下载策略和 Docker 连接写进本进程环境，之后的 docker 命令、run-acp.py 的辅助函数和 Harbor 都沿用。
        os.environ.update(execution_env(settings))
        profile = profiles.profile(record["harness"])
        if profile.harness == "deepseek-harness":
            name = profile.credentials[0]
            if not os.environ.get(name):
                raise ValueError(f"缺少 {name}")
            # 作业里的 DEEPSEEK_API_KEY 写的是占位符 "${<api_key_env>}"（config.acp.json 顶层的 api_key_env），Harbor 启动智能体时从本进程环境取值替换。
            # 运行声明里的凭据名是 TB21_API_KEY（profile.credentials[0]），与占位符里的名字不同，所以这里把值复制过去；值只来自这一个已声明的环境变量。
            os.environ[settings["api_key_env"]] = os.environ[name]

        task_id = record["task_id"]
        manifest = read_json(ROOT / "tasks" / task_id / "manifest.json")
        # 题目来自分支目录（正式分支或冻结副本），复制到运行目录的 task/ 下交给 Harbor。
        source = self.branches / record["branch_id"]
        task = directory / "task" / task_id
        branch = read_json(source / 'branch.json')
        native = branch.get('recipe', {}).get('native_original') is True
        if native:
            # 题包的原题模式由各题的生成器自己装配评分（例如把 scoring_entry.py、task_score.py 放进 tests/ 并改写 test.sh），可能与公开的 Terminal-Bench 评分器不同。
            # 原题对照要按公开评分器运行，所以不用分支目录，直接暂存原题。
            # native_original 只配合 mode='original' 使用，见 adapter.original_branch()。
            if branch['params'].get('mode') != 'original':
                raise ValueError('只有原题对照可以使用原始评分脚本')
            # 暂存脚本在评测目录的 scripts/ 下：用硬链接复制原题，并把安装源改写成 config.acp.json 配置的镜像站。
            spec = importlib.util.spec_from_file_location('tb21_sources', BENCH / 'scripts/prepare-tuna-sources.py')
            staging = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(staging)
            staging.prepare_tasks(BENCH / 'datasets/tasks', task.parent, [task_id], settings)
        else:
            # Harbor 的题目目录由 task.toml、instruction.md、tests/、environment/ 组成；分支目录里的 branch.json、acceptance.json 不带给它。
            task.mkdir(parents=True)
            for name in ('task.toml', 'instruction.md'):
                shutil.copyfile(source / name, task / name)
            for name in ('tests', 'environment'):
                shutil.copytree(source / name, task / name)

        # 运行记录必须写明执行框架，按它重建作业。
        harness = record["harness"]
        using_deepseek = harness == "deepseek-harness"
        using_codex = harness == "codex-acp"
        using_rrsi = harness == 'rrsi-terminus2'
        # job_config(settings, directory, [], None) 先生成作业骨架（环境、重试策略、指向整个题库的 datasets），再按框架替换 agents[0]。
        if using_rrsi:
            job = job_config(settings, directory, [], None)
            # RRSI 是宿主机智能体，配置里没有 env：凭据只放进本进程环境，见 harnesses/rrsi/launch.py 的 agent_config()。
            job['agents'] = [rrsi.agent_config(config, record['snapshot'])]
        elif using_deepseek:
            # package=True 让 import_path 指向任务包的 PackageDeepSeekACP：先上传公开输入，再启动 ACP 会话。
            job = job_config(settings, directory, [], None)
            job["agents"] = [deepseek_agent_config(
                settings, config["model"], config["output_tokens"], package=True)]
        elif using_codex:
            # Codex 同样用任务包的 PackageCodexACP（codex_acp.py）。
            job = job_config(settings, directory, [], None)
            job["agents"] = [codex_agent_config(
                settings, config["model"],
                context_window=config["context_window"],
                reasoning_effort=config["reasoning_effort"], package=True)]
            # Terminal-Bench 的 stdio 服务统一由 Harbor 在创建 ACP 会话时传入。
            codex_env = job["agents"][0]["env"]
            codex_config = json.loads(codex_env["CODEX_CONFIG"])
            codex_config.get("mcp_servers", {}).pop("terminal-bench", None)
            # 在首轮请求前发现 stdio 服务的工具，避免网关会话等待延迟发现。
            codex_config.setdefault("features", {})["mcp_lazy_stdio_startup"] = False
            codex_env["CODEX_CONFIG"] = json.dumps(codex_config)
        # run-acp.py 是评测的原题批跑脚本，这里按文件路径加载它，只借用两个函数：render_compose() 把评测的 compose.acp.yaml 模板渲染成本次运行的 compose.acp.yaml，
          # 按框架决定挂载哪个执行框架的运行时；pull_images() 检查题目镜像。
        # 原题和任务包走的是同一组挂载。
        spec = importlib.util.spec_from_file_location("tb21_base_runner", BENCH / "run-acp.py")
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        compose = helper.render_compose(
            settings, directory, deepseek=using_deepseek, codex=using_codex, host_agent=using_rrsi)
        # 模板渲染完后追加两条只读挂载：容器内的 MCP 服务脚本 terminal_mcp.py，以及宿主机中继的套接字（容器内路径 /opt/tb21-budget/relay.sock）。
        # chr(10) 是换行，让每条挂载各占一行。
        if using_codex:
            terminal_mcp = PROJECT / "env_interface/adapters/terminal_bench/terminal_mcp.py"
            with compose.open("a") as stream:
                stream.write(
                    f'      - "{terminal_mcp}:/opt/tb21/terminal_mcp.py:ro"' + chr(10)
                    + f'      - "{self._codex_socket_path}:/opt/tb21-budget/relay.sock:ro"'
                    + chr(10)
                )
            # CodexACP 用这三个参数启动容器内的 codex_budget.py：context_window 与 output_tokens 用于预算检查，upstream 是中继套接字在容器内的路径。
            job["agents"][0]["kwargs"].update(
                upstream="/opt/tb21-budget/relay.sock",
                context_window=config["context_window"],
                output_tokens=config["output_tokens"],
            )
        # 容器挂载换成上面渲染的文件；把骨架里指向整个题库的 datasets 换成这次运行暂存的唯一一道题。
        job["environment"]["kwargs"] = {"extra_docker_compose": [str(compose)]}
        job.update(datasets=[], tasks=[{"path": str(task)}])
        # 运行时清单取自两处：题包 manifest 的 runtime（inputs、artifacts、probe 等），
          # 叠充分支 branch.json 的 facts.runtime（生成分支时由 layers.py 写入，两阶段提交会追加各阶段的产物）。
        # 同名键以分支为准。
        branch_runtime = branch.get("facts", {}).get("runtime", {})
        runtime = {**manifest["runtime"], **branch_runtime}
        # 原题对照不上传输入，也不收集产物。
        if native:
            runtime = {'inputs': [], 'artifacts': []}
        agent = job["agents"][0]
        # override_timeout_sec 是 Harbor 对单个试次的答题时限，取生效预算的 timeout_sec；到时 Harbor 记 AgentTimeoutError。
        agent["override_timeout_sec"] = config["timeout_sec"]
        # input_uploads 是智能体安装后上传进容器的公开输入，每项 {source: 宿主机路径, target: 容器内目录}。
        agent["kwargs"]["input_uploads"] = [
            {"source": str(task / item["source"]), "target": item["target"]}
            for item in runtime["inputs"]
        ]
        # environment_probe 是上传后执行的环境探测命令，输出写进 agent/package-inputs.txt，失败即报错。
        agent["kwargs"]["environment_probe"] = runtime.get("probe", "")
        # 两阶段提交：v2_stage 由 TerminalInteractionLayer 写进 runtime。
        # private 是宿主机上存放阶段快照与参考答案的目录，python 是宿主机上运行 v2_checks.py 检查每次提交用的解释器。
        if runtime.get("v2_stage"):
            agent["kwargs"]["v2_stage"] = {
                "private": str(task / "tests/v2-private"),
                "python": str(ROOT / ".venv/bin/python"),
            }
            # replay_docker 是重放提交用的 Docker 客户端与连接方式；只有分支 runtime 声明了 v21_stage_replay 才带上，由宿主机侧的 StageExchange 使用。
            if runtime.get("v21_stage_replay"):
                agent["kwargs"]["v2_stage"]["replay_docker"] = [
                    settings["docker_bin"], "-H", settings["docker_host"],
                ]
        # 公开审计使用独立的受限网络，原题衍生版继续复用原题镜像与下载规则。
        restricted_audit = task_id in {"feal-differential-cryptanalysis", "password-recovery"} and bool(branch_runtime)
        if restricted_audit and using_deepseek:
            # 合成审计只连接模型网关，不经过下载代理。
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                        "ALL_PROXY", "all_proxy"):
                agent["env"][key] = ""
        # artifacts 是 Harbor 在会话结束后从容器取回的文件，落到试次目录的 artifacts/ 下。
        job["artifacts"] = runtime["artifacts"]
        # Harbor 在会话结束后上传 tests 并执行评分。
        job["verifier"] = {"env": {"PYTHONDONTWRITEBYTECODE": "1"}}
        # 原题的评分脚本要自己安装依赖，所以评分器环境带上下载策略，并指定 uv 缓存和安装事件日志的位置。
        if native:
            from tb21_acp.config import download_env
            job['verifier']['env'].update(download_env(settings, container=True),
                BASH_ENV='/opt/tb21/scripts/verifier-observer.sh', TB21_STAGE='verifier',
                TB21_SETUP_LOG='/logs/verifier/tb21-setup-events.tsv', UV_CACHE_DIR='/opt/tb21-cache/uv-cache',
                UV_PYTHON_INSTALL_DIR='/opt/tb21-cache/verifier-python')
        # 作业落盘，Harbor 子进程和事后排查都以它为准。
        write_json(directory / "job-config.json", job)
        # skip_pull=True 表示只检查不拉取：题目镜像未缓存时抛 "镜像未缓存：…"，这次运行以 error 结束。
        # restricted_audit 为真（公开审计的两道题）时跳过这项检查。
        if not restricted_audit:
            helper.pull_images([task_id], directory, settings, skip_pull=True)
        return job


async def _execute_job(config):
    """用 Harbor 跑一个作业：config 是 _prepare_job() 返回的字典，校验成 JobConfig 后创建并运行 Job。

    返回 Harbor 的 Job.run() 的结果。
    harbor 只有 harbor_python 指定的解释器里才有，所以导入放在函数体内：
    submit() 所在的任务包解释器导入本模块时不会因此失败。
    """
    from harbor.job import Job
    from harbor.models.job.config import JobConfig

    job = await Job.create(JobConfig.model_validate(config))
    return await job.run()
