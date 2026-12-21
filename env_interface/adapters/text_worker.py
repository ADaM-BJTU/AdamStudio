"""标准文本题的后台 worker：发出一次模型请求，并在模型上下文之外判分。

SkillsBench 一类的评测把题交给执行框架，在容器里跑；文本题没有这些，只有一次问答。
TextAdapter.run 正式提交时以独立会话启动本模块（python -B -m env_interface.adapters.text_worker <评测> <run_id>）。
它只在 output/runs/<run_id>/ 里写两样东西：answer.txt（模型的回答）和更新后的 run.json（completed 或 error）。

"在模型上下文之外判分"指：发给模型的请求里只有题面一段文字，没有工具、没有系统提示、没有标准答案；
标准答案（datasets/raw/<题号>/expected.txt）要等模型返回之后才由本进程读取，用来比对。
模型既看不到答案，也没有任何手段影响比对。
上游是 core.runs.submit，下游是项目默认求解模型的接口与 tools.records。
"""
import os
import sys
from urllib.request import Request, urlopen
import json

from env_interface import api
from env_interface.core.runs import finish
from tools.records import now, write_json
from .text_tasks import TextAdapter, file_text


def complete(adapter, prompt):
    """向项目默认求解模型发一次对话补全请求，返回回答文本。

    请求体只有三项：model（WB_SOLVER_MODEL_ID）、max_tokens（WB_SOLVER_MAX_OUTPUT_TOKENS）和一条 user 消息（content 就是 prompt，
      即渲染后的题面）。
    地址取 WB_SOLVER_URL；凭据从环境变量取，变量名是 adapter.profile() 返回的第二个值，以 Bearer 头发送。
    超时 150 秒。
    返回的是响应里 choices[0].message.content。
    网络错误、超时、非成功响应都以异常形式抛给 execute。
    """
    settings, key = adapter.profile()
    body = dict(model=settings['WB_SOLVER_MODEL_ID'], max_tokens=int(settings['WB_SOLVER_MAX_OUTPUT_TOKENS']),
                messages=[dict(role='user', content=prompt)])
    request = Request(settings['WB_SOLVER_URL'], data=json.dumps(body).encode(), headers={
        'Authorization': 'Bearer ' + os.environ[key], 'Content-Type': 'application/json'})
    with urlopen(request, timeout=150) as response:
        return json.load(response)['choices'][0]['message']['content']


def execute(adapter: TextAdapter, run_id):
    """跑完一次已排队的运行：调模型、保存回答、比对标准答案并写回终态。

    步骤：
    1. 读 run.json，状态必须是 queued，否则抛 ValueError('运行已派发')，防止同一个 run_id 被派发两次；
    2. 状态改为 running，记下 started_at 与本进程的 pid（评测中心用 pid 发现 worker 意外退出）；
    3. 按 run.json 里的 task_id 重新加载题目，按 branch_id 取分支参数，用 instruction(normalize(params)) 渲染题面。
       题面不是从分支目录读的，而是从登记时核对过指纹的源材料重新渲染；
    4. 调模型。
       回答不是字符串时抛 ValueError('模型输出格式错误')；是的话原样写进 answer.txt；
    5. 这时才读标准答案：两边各去掉首尾空白后逐字相等即通过。
       run.json 写成 completed，reward 是 1.0 或 0.0，tests 是 {'tests': 1, 'passed': 0 或 1, 'failed': 1 或 0}。
    任何一步抛异常都把 run.json 写成 error，error 只记异常的类名（如 TimeoutError、ValueError），不记消息文本：消息里可能带着地址或请求内容。
    """
    record = adapter.status(run_id)
    if record['status'] != 'queued':
        raise ValueError('运行已派发')
    directory = adapter.service.runs / run_id
    record.update(status='running', started_at=now(), pid=os.getpid())
    write_json(directory / 'run.json', record)
    try:
        task = adapter.service.package(record['task_id'])
        branch = adapter.service.get_branch(record['branch_id'])
        answer = complete(adapter, task.instruction(task.normalize(branch['params'])))
        if not isinstance(answer, str):
            raise ValueError('模型输出格式错误')
        (directory / 'answer.txt').write_text(answer, encoding='utf-8')
        # 判分在模型返回之后才读标准答案：它从未进入上面的请求，模型也没有工具可以碰到它。
        passed = answer.strip() == file_text(task.answer).strip()
        finish(directory, record, 'completed', reward=float(passed), tests={'tests': 1, 'passed': int(passed), 'failed': int(not passed)})
    except Exception as exc:
        finish(directory, record, 'error', error=type(exc).__name__)


# 命令行参数：<评测的 benchmark_id> <run_id>。
# api.adapter 只能取到已注册的评测，也就是材料与登记指纹仍一致的评测。
if __name__ == '__main__':
    execute(api.adapter(sys.argv[1]), sys.argv[2])
