"""跨评测共用的 JSON 记录读写和标识。

上游是 env_interface（运行记录 run.json、分支记录 branch.json）、评测的运行器（plan.json、done.json 等批次文件）和 harnesses/rrsi/profile.py（revision.json）。
这些记录在运行期间会被别的进程轮询：Studio 后端读 run.json 判断一次运行是否结束，评测中心读 plan.json 和逐个 case 文件。
所以写入必须原子（write_text / write_json）：读者读到的要么是旧文件的完整内容，要么是新文件的完整内容，不会是写了一半的 JSON。

标识符（identifier()）来自用户在界面上输入的题目 ID、分支 ID、批次 ID，随后会被拼进路径，所以要先过一道白名单。
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from uuid import uuid4


def now():
    """当前 UTC 时刻的 ISO 8601 字符串，带微秒和显式时区。

    例：'2026-12-17T01:50:01.847505+00:00'。
    用于记录里的时间字段（如批次 done.json 的 finished），读的一侧用 datetime.fromisoformat() 就能还原，不需要猜时区。
    """
    return datetime.now(timezone.utc).isoformat()


def write_text(path, text):
    """原子替换文件：先写同目录的临时文件，再替换目标。

    从原题硬链接复制出的分支目录里，写入落到新文件，原题保持原样。
    例：Terminal-Bench 用 cp -al 复制题目数据，分支目录里的文件与原题指向同一个 inode；直接打开文件写入会改到共用的 inode，原题也跟着变。
    这里写的是另一个文件再 rename，共用的 inode 不被触碰。

    rename 发生在同一个目录内，是原子的：正在轮询 path 的进程要么还看到旧文件，要么看到完整的新文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # 不同请求各用自己的临时文件，避免并发写入时互相覆盖。
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    finally:
        # replace 成功后临时文件已经不存在（missing_ok 正是为这种情况）；写入中途失败时在这里清掉残留。
        temporary.unlink(missing_ok=True)


def write_json(path, value):
    """原子替换记录，轮询只能读到完整 JSON。

    文件内容是缩进 2 格、非 ASCII 字符原样保留（ensure_ascii=False）的 JSON，末尾带一个换行。
    例：harnesses/rrsi/registry/<commit>/revision.json 和各评测 output/ 下的 run.json 都是这样写出的。
    """
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_json(path):
    """读取 JSON 文件并返回解析结果（字典、列表或标量）。

    例：read_json(<项目根>/harnesses/rrsi/registry/be50316e1db05914068a973f322770ef08ed7ba1/revision.json) 返回
    {'commit': 'be50316e…', 'tree': 'e218366d…', 'label': 'H0 · Baseline', 'sha256': 'f3bdc20a…'}。

    文件不存在、不是 UTF-8 或不是合法 JSON 时直接抛出底层异常（OSError、UnicodeDecodeError、json.JSONDecodeError），不做兜底：调用方约定这个文件由自己这一侧写出，
      读不出就是出了问题，应当暴露出来。
    """
    return json.loads(path.read_text(encoding="utf-8"))


def identifier(value):
    """校验一个标识符并原样返回；不合规时抛 ValueError，消息是"标识仅支持字母、数字、短横线、下划线和点"。

    标识符随后会被拼进路径，
      例如 env_interface/adapters/terminal_bench/adapter.py 用 identifier(task_id) 拼 <题包目录>/tasks/<task_id>/manifest.json，
      所以这里是一道白名单。
    正则是 [A-Za-z0-9][A-Za-z0-9_.-]{0,120}：
    首字符必须是字母或数字，其余只能是字母、数字、下划线、点、短横线，最长 121 个字符。

    接受的真实例子：'nginx-request-logging'、'terminal-bench-2.1'、'run-20261215T023058-490a0328'、'A_b.c-d'。
    拒绝的例子：
    - ''、None、123：不是非空字符串；
    - '../x'、'.hidden'、'-x'、'_x'：首字符不是字母或数字。
      首字符受限后，'..' 开头的相对路径进不来；
    - '/abs/path'、'a/b'、'a b'、'a:b'、'a\\n'、'中文'：含白名单以外的字符。
      换行也在其中，标识符不会跨行；
    - 'a' * 122：超过 121 个字符。
    """
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}", value):
        raise ValueError("标识仅支持字母、数字、短横线、下划线和点")
    return value


def new_id(prefix):
    """生成一个新的 ID：'<前缀>-<UTC 时间戳>-<8 位十六进制>'。

    时间戳的格式是 %Y%m%dT%H%M%S，随机部分取 uuid4 的前 8 位，所以同一前缀的 ID 按字典序排序就是按时间排序。
    例：new_id('run') 得到 'run-20261217T015001-3c1cc0fe'，new_id('batch') 得到 'batch-20261217T015001-ee237d6a'。

    常用前缀 run、batch、suite、oracle 生成的 ID 都满足 identifier()。
    env_interface/core/runs.py 用它生成运行 ID，Studio 的评测中心用它生成批次 ID。
    """
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"{prefix}-{timestamp}-{uuid4().hex[:8]}"
