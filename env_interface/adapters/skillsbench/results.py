"""从 BenchFlow 的原生记录读取单题评分。

BenchFlow 每跑一道题（一个试次）就写一个目录 <分支>__<8 位随机后缀>/，
  里面有 result.json（评分与异常）、verifier/ctrf.json（pytest 的逐项汇总）和 agent/ 下的轨迹。
这里读的是 BenchFlow 自己的记录格式，不是本项目统一的试次形状；对外公开的试次字段由 core.runs.trials 从 run.json 归一得出。

本模块只读前两个文件，给两处用：SkillsBenchTask.acceptance 读 Oracle 验收的结果，worker 读一次运行的最终评分。
以 output/ 下一个真实的作业目录为例：

    codex-smoke/2026-12-03/codex-two-more/2026-12-03__21-40-45/citation-check__265870d8/result.json
        task_name = 'citation-check'，rewards = {'reward': 1.0}，error = null
    codex-smoke/2026-12-03/codex-two-more/2026-12-03__21-40-45/citation-check__265870d8/verifier/ctrf.json
        results.summary = {'tests': 9, 'passed': 9, 'failed': 0, …}
"""
from tools.records import read_json


def read_trial(directory, branch_id):
    """在 BenchFlow 输出目录中按 branch_id 查找最新一次试次的 result.json 与 ctrf.json，返回 reward/error/tests。

    directory 是一次提交的输出目录。
    用 rglob 找出它下面所有的 result.json，按完整路径倒序排：路径里的作业目录名是 BenchFlow 的时间戳 <YYYY-MM-DD>__<HH-MM-SS>，倒序即最新的作业在前，
      所以同一分支跑过多次时取最新一次。
    逐个读 result.json，task_name 等于 branch_id 的第一个命中就是要找的试次（试次目录名是 <task_name>__<随机后缀>，
      但代码只认 result.json 里的 task_name）。
    返回的字典有三项：
    - reward：rewards.reward，是 0.0 / 1.0 这样的浮点数；verifier 没跑成时 result.json 里没有它，得到 None；
    - error：先取 error，再取 verifier_error。
      前者是 Agent 侧的异常（如超时），后者是判分脚本的异常；BenchFlow 在没有问题时会写空字符串，所以用 or 而不是判断是否为 None；
    - tests：同级 verifier/ctrf.json 里 results.summary 的 passed / failed / tests 三项，用来核对终点裁剪后实际跑了多少项测试。
      ctrf.json 不存在（verifier 没跑完）时三项都是 None。
    另带 result_path（命中的 result.json 路径）。
    directory 下没有 task_name 匹配的 result.json 时返回
    {'reward': None, 'error': 'BenchFlow 未写入该任务的结果'}。

    例（directory 是 output/ 下的作业目录）：
    - read_trial(…/codex-two-more/2026-12-03__21-40-45, 'citation-check') 返回 {'reward': 1.0,
      'result_path': '…/citation-check__265870d8/result.json', 'error': None,
      'tests': {'passed': 9, 'failed': 0, 'tests': 9}}；
    - 另一个作业目录里的 jpg-ocr-stat：Agent 超时但判分照跑，reward 是 0.0，error 是 'Agent prompt exceeded wall-clock budget 1800s'；
    - verifier 超时的一次：reward 是 None，error 是 'verifier timed out after 240.0s'，tests 三项都是 None。
    """
    # 按路径倒序遍历：作业目录名是时间戳，最新的作业排在最前，同一分支跑过多次时取到最新一次。
    for path in sorted(directory.rglob("result.json"), reverse=True):
        result = read_json(path)
        if result.get("task_name") != branch_id:
            continue
        reward = (result.get("rewards") or {}).get("reward")
        error = result.get("error") or result.get("verifier_error")
        # 逐项测试的汇总来自 verifier 的 ctrf.json，用来核对终点裁剪后实际跑了多少项测试。
        ctrf = path.parent / "verifier" / "ctrf.json"
        summary = read_json(ctrf)["results"]["summary"] if ctrf.is_file() else {}
        tests = {key: summary.get(key) for key in ("passed", "failed", "tests")}
        return {"reward": reward, "result_path": str(path), "error": error, "tests": tests}
    return {"reward": None, "error": "BenchFlow 未写入该任务的结果"}
