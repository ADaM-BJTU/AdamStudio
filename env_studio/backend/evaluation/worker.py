"""批次的执行子进程：每个并发槽位一个进程，按计划逐题准备、提交并回收结果。

上游是同包的 center.py（submit 是唯一的启动者）；下游是 project.api（经适配器的 snapshot 视图准备、提交、查询运行）和 env_interface.core.layout 定出的批次目录。
它不在服务进程里运行：由 submit() 放进独立的会话启动，输出写进批次的 worker.log，状态全部经批次目录里的文件回传，由 center.batch() 读取。

用法：python -m env_studio.backend.evaluation.worker <benchmark> <batch_id> [<slot>] 不带 slot 时是派发者（dispatch），
  按计划的 concurrency 为每个槽位启动一个执行进程并等它们结束；带 slot 时是执行进程（worker），只处理 plan['cases'] 里序号对 concurrency 取余等于 slot 的题。

批次目录 output/batches/<batch_id>/ 的内容，随执行陆续出现：

    ├── plan.json        submit() 写入的计划，执行期间只读
    ├── worker.log       派发者和执行进程的标准输出与错误（submit() 以追加方式打开并交给子进程）
    ├── branches/        分支的冻结副本（适配器支持冻结时才有）
    ├── case-000.json …  每道题的最新记录，第一次 mark() 时出现
    ├── stop             请求停止时由 center.stop 创建的空文件
    └── done.json        派发者收尾时写入：{"finished": <时间>, "ok": <执行进程是否都正常退出>}

一道题的记录里，events 是状态序列。
真实的 batch-20261214T114354-46290472 的 case-001.json 里是 checking → accepted → queued → preparing → running → completed：checking、accepted、queued、completed 由本模块写入，
  preparing、running 是适配器 status() 报告的运行状态。
"""
import os
import subprocess
import sys
import time
import traceback

from tools.records import identifier, now, read_json, write_json

from ..platform import project
from . import catalog
from .center import batches_dir


def check_branch(case, benchmark):
    """计划核对之后分支被改动或删除时拒绝运行。

    用 catalog.version() 重算分支记录的指纹，与计划里记下的 case['version'] 比对；分支不在了或指纹变了就抛 ValueError（"分支已变动，请重新检查评测计划"），
      这道题按准备失败处理。
    execute() 在冻结分支之前和验收之后各调用一次。
    """
    rows = project.api.list_branches(benchmark, case['task'])
    if not any(b['branch_id'] == case['branch'] and catalog.version(b) == case['version'] for b in rows):
        raise ValueError('分支已变动，请重新检查评测计划')


def execute(folder, index, case, benchmark, plan, slot):
    """执行一道题：准备、验收、提交运行、等待结果。
    完整堆栈只写进 worker.log。

    folder 是批次目录，index 是这道题在 plan['cases'] 里的序号，case 是计划里的那一项，slot 是并发槽位编号（转给适配器的 run()，需要互斥的执行器据此选锁）。
    每一步都经 mark() 落盘：更新 case 的 status、往 events 追加一条 {at, state}、原子重写 case-NNN.json；center.batch() 读到的就是它。

    流程与写入的状态：
    1. checking：取绑定到批次目录的适配器视图（snapshot）。
    2. 原题对照（kind 为 original）调 original_branch() 现场物化；分支对照先 check_branch() 核对指纹，再 freeze() 把分支复制进批次的 branches/，
         用副本的编号运行。
    3. 验收（acceptance）必须通过。
       分支对照在验收之后再核对一次：冻结和验收期间分支仍可能被编辑。
    4. accepted：到这里才看 stop 文件，有就记 cancelled 并返回，不提交运行。
    5. 提交运行并记 queued：config 是 plan['submit']（框架、模型、重复次数、框架的固定参数）加上这道题的 budget['values']（时限、输出上限、上下文窗口、推理强度）。
       预算因题而异，所以不放在 submit 里。
    6. 每 3 秒查一次 status()：状态变了就记下来；到 completed 或 error 时取 results()。
       只有试次数等于计划的重复次数、且每个试次的 passed 都不是 None（没有出错、有评分）才记 completed，否则记 error。
       运行记录里的 pid 已经不存在而状态还没到终态时，按"评测进程意外退出"记 error。

    出错时的处理：任何异常都被末尾的 except 接住，这道题记 error，reason 是"题目准备或验收失败"或"任务提交或状态查询失败"加上异常的类名。
    完整堆栈用 traceback.print_exc() 写到标准错误，
      而本进程的标准错误是 submit() 交给它的 <项目根>/benchmarks/<评测>/output/batches/<batch_id>/worker.log，
      与 plan.json、case-NNN.json 在同一个目录。
    堆栈不写进 case 文件，是因为 case 文件的内容会原样出现在返回给浏览器的 JSON 里，而堆栈和异常消息可能带着磁盘路径、命令行乃至凭据；浏览器只拿到异常类名，排查时到服务器上看 worker.log。
    """
    path = folder / f'case-{index:03d}.json'

    def mark(state, **kwargs):
        """把这道题的当前状态落盘：合并进 case，追加一条事件，原子替换 case 文件。"""
        case.update(status=state, **kwargs)
        case['events'].append({'at': now(), 'state': state})
        write_json(path, case)

    try:
        mark('checking', started=now())
        # 批次在分支的冻结副本上运行，之后的编辑不影响已核对的计划。
        view = project.api.adapter(benchmark).snapshot(folder / 'branches')
        if case['kind'] == 'original':
            # 原题的分支编号计划里留空，到这里才由适配器物化出来。
            branch = view.original_branch(case['task'])
        else:
            check_branch(case, benchmark)
            branch = view.freeze(case['branch'])['branch_id']
        if not view.acceptance(branch).get('passed'):
            raise ValueError('验收未通过')
        if case['kind'] == 'branch':
            check_branch(case, benchmark)
        mark('accepted')
        if (folder / 'stop').exists():
            mark('cancelled')
            return
        # 预算参数在这里按题并入（build_plan 的 submit 里没有它们）；模型没有预算声明时 case 里没有 budget。
        config = {**plan['submit'], **(case['budget']['values'] if 'budget' in case else {})}
        run = view.run(branch, config, slot=slot)
        mark('queued', branch=branch, run_id=run['run_id'])
        while True:
            status = view.status(run['run_id'])
            state = status['status']
            if state in ('completed', 'error'):
                results = view.results(run['run_id'])
                valid = len(results) == plan['config']['repeats'] and all(row['passed'] is not None for row in results)
                mark('completed' if state == 'completed' and valid else 'error', results=results, finished=now(),
                     reason=None if valid and state == 'completed' else '执行异常或原生评分不完整')
                return
            if status.get('pid'):
                # 信号 0 不做任何事，只在进程不存在时抛 ProcessLookupError：用来发现评测进程已经悄悄退出。
                try:
                    os.kill(status['pid'], 0)
                except ProcessLookupError:
                    if view.status(run['run_id'])['status'] in ('completed', 'error'):
                        continue
                    raise RuntimeError('评测进程意外退出') from None
            # 适配器报告的运行状态（如 preparing、running）变化时记一笔，界面据此显示进度。
            if state != case['status']:
                mark(state)
            time.sleep(3)
    except Exception as exc:
        # 完整堆栈打到标准错误，也就是批次目录的 worker.log（见模块说明）。
        # case 文件只记异常类名：它的内容会原样进入返回给浏览器的 JSON，堆栈和异常消息里可能有磁盘路径、命令行乃至凭据。
        traceback.print_exc()
        reason = '题目准备或验收失败' if case['status'] == 'checking' else '任务提交或状态查询失败'
        mark('error', finished=now(), reason=f'{reason} · {type(exc).__name__}')


def worker(benchmark, batch_id, slot):
    """一个并发槽位的执行进程：领取序号对 concurrency 取余等于 slot 的题，按顺序逐道执行。

    每道题开始前先看 stop 文件：存在就把这道题写成 cancelled（只改 status，没有 started、run_id 等字段），本槽位后面的题也都这样处理。
    领取是静态的，所以先完工的槽位不会去接别的槽位的题。
    """
    folder = batches_dir(benchmark) / identifier(batch_id)
    plan = read_json(folder / 'plan.json')
    for index, case in enumerate(plan['cases']):
        if index % plan['concurrency'] != slot:
            continue
        if (folder / 'stop').exists():
            write_json(folder / f'case-{index:03d}.json', {**case, 'status': 'cancelled'})
            continue
        execute(folder, index, case, benchmark, plan, slot)


def dispatch(benchmark, batch_id):
    """派发者：按计划的 concurrency 启动执行进程，等它们全部退出后写 done.json。

    done.json 的 ok 只在启动的执行进程数等于 concurrency、且退出码全是 0 时为真；它决定批次最终是 completed（请求过停止则是 cancelled）还是 error（见 center.batch）。
    启动进程失败（OSError）时进入 finally：已启动的照常等待，最后写出 ok 为假的 done.json，批次不会永远停在 running；异常本身继续向上抛，本进程以非零退出码结束，
      堆栈在 worker.log。
    """
    folder = batches_dir(benchmark) / identifier(batch_id)
    plan = read_json(folder / 'plan.json')
    processes = []
    try:
        for slot in range(plan['concurrency']):
            processes.append(subprocess.Popen([sys.executable, '-B', '-m', 'env_studio.backend.evaluation.worker',
                                                benchmark, batch_id, str(slot)], cwd=project.ROOT))
    finally:
        codes = [process.wait() for process in processes]
        write_json(folder / 'done.json', {'finished': now(), 'ok': len(codes) == plan['concurrency'] and not any(codes)})


if __name__ == '__main__':
    # 命令行两个参数（评测、批次）是派发者，三个参数（再加槽位）是执行进程。
    if len(sys.argv) == 3:
        dispatch(sys.argv[1], sys.argv[2])
    else:
        worker(sys.argv[1], sys.argv[2], int(sys.argv[3]))
