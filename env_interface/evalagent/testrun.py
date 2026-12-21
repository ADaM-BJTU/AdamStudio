"""测试：把构建好的难臂和对照臂交给被测模型，交替各跑 k 轮，每次试次落一份证据包。

交替提交（对照、难臂、对照、难臂……）而不是先跑完一臂再跑另一臂：两臂的成绩要在同一时段的模型通道状态下比较，
模型服务端的波动在相邻两次试次之间最小。

一个处方的一次测试在磁盘上（<轮次目录>/<对象名>/<处方名>/test/）：

    ├── trials.json           每次试次一行，按提交顺序
    └── <角色>-<轮次>.json    该试次的证据包（evidence.pack 的输出）

例：trials.json 的一行是

    {'role': 'variant', 'round': 2, 'branch_id': '<题号>-ev-sla-boundary', 'run_id': 'run-…', 'reward': 0.5,
     'clean': True, 'noise': [], 'failed_checks': ['sla window off-by-one'], 'trial': '<题号>__AbCdEf',
     'duration_min': 3.2, 'cost_usd': 0.021, 'finished': True}

成绩与噪声码的提取沿用 evolve.py 的 _inspect_completed_run；这里另处理它没有处理的三件事：
- 分集锁：同一分集同时只能跑一个原生作业，别的作业占着锁时这次提交会立刻以 error 结束、不产生试次；
  这种情况等锁释放后重新提交，不计入试次数，记在 lock_waits 上；
- 等待超时：不取消试次（它还在后台跑），这一行记 finished 为 False 后暂停整个测试，下次调用从 trials.json 接着等；
- 被测模型用哪一个：由评测自己的运行配置决定（api.run 不带模型参数），这里不选模型。

上游是 round.py；下游是 registry.api（提交与查询运行）、evolve._inspect_completed_run 和 evidence.pack。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import time
from typing import Any

from tools.records import now, read_json, write_json
from tools.metrics import read_trial
from ..evolve import TERMINAL_RUN_STATES, TRANSIENT_NOISE_CODES, _inspect_completed_run
from ..registry import REPO_ROOT, api
from . import evidence

# 等分集锁时每次睡多久（秒）。
LOCK_POLL_SEC = 60
# 作业没启动时的重新提交：同分集没有别的作业在跑（例：驱动刚重启、状态还没对上）也再试几次，每次先等这么久。
LAUNCH_RETRIES = 3
LAUNCH_RETRY_SEC = 20
# 运行记录里算"还在跑"的状态。
ACTIVE_RUN_STATES = frozenset({"queued", "running"})
# 模型通道不可用时报错里的字样：额度用完、触发频率限制、账户被限制。试次的 agent 日志里出现这些，说明这次失败是通道的问题。
OUTAGE_MARKS = ("credits exhausted", "exceeds frequency limit", "restricted this account", "dsh: quota")
# 等通道恢复时，每一段最多睡这么久（秒）；提示里给了恢复时刻就等到那之后，没给就每 5 分钟再试一次。
OUTAGE_MAX_PAUSE_SEC = 1800.0
OUTAGE_PROBE_SEC = 300.0
_RESET_AT = re.compile(r"reset at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*utc([+-])(\d{1,2})(?::(\d{2}))?")
# 写进试次行的行为特征（settle.behavior_shift 两臂比较用）。
BEHAVIOR_KEYS = ("steps", "tool_calls", "tools", "writes", "actions", "final_reason", "tool_errors")


def outage_pause(text: str) -> float:
    """通道报错之后先睡多久再试（秒）：报错里写了恢复时刻就等到那之后一分钟，没写就等 5 分钟；一段最多 30 分钟。

    例：报错里写 'reset at 2026-12-20 19:17:00 UTC+8'，现在是 10:53 UTC，返回 1440.0。
    """
    found = _RESET_AT.search(text.lower())
    if found:
        try:
            offset = timedelta(hours=int(found.group(3)), minutes=int(found.group(4) or 0))
            reset_at = datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S") - (offset if found.group(2) == "+" else -offset)
            return min(OUTAGE_MAX_PAUSE_SEC, max(60.0, (reset_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds() + 60))
        except ValueError:
            pass
    return OUTAGE_PROBE_SEC


def channel_outage(run_dir: Path) -> dict[str, Any] | None:
    """这次运行是不是因为模型通道不可用而失败的：看 agent 目录下的日志和 launch.log 的末尾有没有通道报错的字样。

    是的话返回 {'mark': 命中的字样, 'reset_at': 报错里写的恢复时刻（UTC，没有就 None}，不是返回 None。
    例：agent/dsh-stderr.log 里有一行 'dsh: QUOTA: WorkBuddy AI: Credits exhausted…'，返回 {'mark': 'credits exhausted', 'reset_at': None}。
    """
    run_dir = Path(run_dir)
    files = [run_dir / "launch.log", *sorted(run_dir.glob("native/**/agent/*.log"))[:4]]
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[-20000:].lower()
        except OSError:
            continue
        for mark in OUTAGE_MARKS:
            if mark in text:
                found = _RESET_AT.search(text)
                reset_at = None
                if found:
                    try:
                        offset = timedelta(hours=int(found.group(3)), minutes=int(found.group(4) or 0))
                        reset_at = (datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S")
                                    - (offset if found.group(2) == "+" else -offset)).replace(tzinfo=timezone.utc).isoformat()
                    except ValueError:
                        reset_at = None
                return {"mark": mark, "reset_at": reset_at}
    return None


def trial_dirs(run_dir: Path) -> list[Path]:
    """一次运行的运行目录里落盘的原生试次目录：有 result.json，并且带 agent/ 或 verifier/。"""
    return sorted(p.parent for p in Path(run_dir).rglob("result.json")
                  if (p.parent / "agent").is_dir() or (p.parent / "verifier").is_dir())


def _busy(benchmark: str, subset: Any, run_id: str | None) -> bool:
    """同一分集里是否有别的作业还在跑：看 output/runs/ 下状态是 queued 或 running、分集相同、编号不同的运行记录。

    原生作业靠分集锁互斥，锁文件本身不好只读地查（系统里的文件锁列表看不到它），所以改看统一接口自己的运行记录。
    记录里没有分集字段的评测，任何在跑的作业都算忙。
    例外：不经统一接口直接启动的原生作业没有运行记录，查不到，这时靠 LAUNCH_RETRIES 的短重试兜底。
    """
    root = evidence.output_root(REPO_ROOT, benchmark) / "runs"
    for path in root.glob("*/run.json"):
        if run_id and path.parent.name == run_id:
            continue
        try:
            rec = read_json(path)
        except (OSError, ValueError):
            continue
        if str(rec.get("status") or "") in ACTIVE_RUN_STATES and (subset is None or rec.get("subset") == subset):
            return True
    return False


def _poll(benchmark: str, run_id: str, *, poll_sec: float, max_wait_sec: float) -> tuple[dict[str, Any], bool]:
    """轮询到运行进入终态或超过 max_wait_sec；返回 (运行记录, 是否超时)。"""
    deadline = time.monotonic() + max_wait_sec
    rec = api.status(benchmark, run_id)
    while str(rec.get("status") or "") not in TERMINAL_RUN_STATES:
        if time.monotonic() >= deadline:
            return rec, True
        time.sleep(poll_sec)
        rec = api.status(benchmark, run_id)
    return rec, False


def run_once(benchmark: str, branch_id: str, run_id: str | None = None, *, poll_sec: float = 20, max_wait_sec: float = 5400,
             lock_wait_sec: float = 3600, transient_retries: int = 1, outage_wait_sec: float = 21600) -> dict[str, Any]:
    """提交一次试次并等到结束（run_id 给了值时接着等那一次），返回摘要。

    摘要含 run_id、reward、clean、hard_noise、timed_out、attempts、lock_waits、record（运行记录）。
    三种不产生有效成绩的情况各自的去向：
    - 作业没启动（多半是分集锁被占）：等一会儿重新提交，不计入试次数；锁被占时最多等 lock_wait_sec 秒，
      锁其实没被占（例：上一个作业刚结束、这一个恰好撞上）时也再试 LAUNCH_RETRIES 次；
    - 瞬时故障（限流、连接重置、镜像中断）：自动重试，最多 transient_retries 次；
    - 模型通道不可用（额度用完、频率限制、账户被限制）：等到报错里写的恢复时刻再提交，不计入试次数，最多等 outage_wait_sec 秒；
    - 等待超时：带着 timed_out=True 返回，试次仍在后台运行。
    """
    attempts, lock_waits, waited, starts = 0, 0, 0.0, 0
    outage_waited = 0.0
    transient = 0
    while True:
        if run_id is None:
            run_id = api.run(benchmark, branch_id, {})["run_id"]
            attempts += 1
        rec, timed_out = _poll(benchmark, run_id, poll_sec=poll_sec, max_wait_sec=max_wait_sec)
        summary = _inspect_completed_run(REPO_ROOT, benchmark, rec)
        summary.update(run_id=run_id, attempts=attempts, lock_waits=lock_waits, timed_out=timed_out, record=rec)
        if timed_out:
            return summary
        # 以 error 结束又没有留下试次：作业根本没启动，多半是分集锁被占。
        # 没启动的作业不携带任何信息，所以等一会儿重新提交，不计入试次数。
        if str(rec.get("status")) == "error" and not trial_dirs(Path(str(rec.get("path") or ""))):
            held = _busy(benchmark, rec.get("subset"), run_id)
            if (held and waited < lock_wait_sec) or starts < LAUNCH_RETRIES:
                pause = LOCK_POLL_SEC if held else LAUNCH_RETRY_SEC
                time.sleep(pause)
                waited += pause
                lock_waits += 1
                starts += 1
                run_id = None
                continue
            return summary
        # 模型通道不可用：这次失败不说明任何问题，等通道恢复后重新提交。
        outage = channel_outage(Path(str(rec.get("path") or ""))) if not summary["is_clean"] else None
        if outage:
            if outage_waited < outage_wait_sec:
                pause = outage_pause(str(rec.get("error") or "")) if outage["reset_at"] is None else max(60.0, _seconds_until(outage["reset_at"]) + 60)
                pause = min(pause, OUTAGE_MAX_PAUSE_SEC, outage_wait_sec - outage_waited)
                time.sleep(pause)
                outage_waited += pause
                lock_waits += 1
                run_id = None
                continue
            summary["outage"] = outage
            return summary
        if not summary["is_clean"] and all(code in TRANSIENT_NOISE_CODES for code in summary["hard_noise"]) and transient < transient_retries:
            transient += 1
            run_id = None
            continue
        return summary


def _seconds_until(iso: str) -> float:
    """离一个 ISO 时刻还有多少秒；解析不了时返回 0。"""
    try:
        return (datetime.fromisoformat(str(iso).replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        return 0.0


def describe(summary: dict[str, Any], index: evidence.TrialIndex) -> dict[str, Any]:
    """把一次运行的摘要整理成 trials.json 里的一行：补上证据包，并把证据包写到 pack_path。

    没有产生试次（作业没启动）时只带运行记录里的错误类别，不写证据包。
    """
    rec = summary.get("record") or {}
    row: dict[str, Any] = {
        "run_id": summary.get("run_id"), "reward": summary.get("reward"), "clean": bool(summary.get("is_clean")),
        "noise": list(summary.get("hard_noise") or []), "timed_out": bool(summary.get("timed_out")), "finished": not summary.get("timed_out"),
        "attempts": summary.get("attempts"), "lock_waits": summary.get("lock_waits"), "submitted_at": rec.get("created_at"),
        "finished_at": rec.get("finished_at"), "error": str(rec.get("error") or "")[:300] or None, "pack": None,
        "outage": summary.get("outage"),
    }
    dirs = trial_dirs(Path(str(rec.get("path") or "")))
    if dirs:
        trial_row = index.row_for(dirs[0])
        if trial_row:
            pack = evidence.pack(trial_row)
            row.update(trial=pack["trial"], failed_checks=evidence.failed_checks(pack), termination=pack["outcome"]["termination"],
                       duration_min=pack["duration_min"], model=pack["model"]["name"],
                       cost_usd=pack["usage"]["cost_usd"] if pack["usage"]["cost_usd"] is not None else _priced_cost(dirs[0]),
                       behavior={k: pack["behavior"].get(k) for k in BEHAVIOR_KEYS})
            row["pack"] = pack
    return row


def _priced_cost(trial_dir: Path) -> float | None:
    """试次记录里没有成本时，按单价表现算一次；算不出返回 None。"""
    try:
        metrics = read_trial(trial_dir, compute_missing=True)
        return metrics.cost_usd if metrics else None
    except Exception:
        return None


def schedule(benchmark: str, control_branch: str, variant_branch: str, k: int, test_dir: Path, index: evidence.TrialIndex, *,
             poll_sec: float = 20, max_wait_sec: float = 5400, lock_wait_sec: float = 3600, outage_wait_sec: float = 21600) -> list[dict[str, Any]]:
    """交替跑 k 轮（对照、难臂各 k 次），每完成一次就把 trials.json 重写一遍；返回全部试次行。

    test_dir 里已有 trials.json 时接着跑：做完的轮次跳过，没做完的那次先接着等它结束。
    每行的 role 是 control 或 variant，round 从 1 数起。
    """
    test_dir = Path(test_dir)
    test_dir.mkdir(parents=True, exist_ok=True)
    path = test_dir / "trials.json"
    rows: list[dict[str, Any]] = read_json(path) if path.is_file() else []
    for round_no in range(1, k + 1):
        for role, branch_id in (("control", control_branch), ("variant", variant_branch)):
            done = [r for r in rows if r.get("role") == role and r.get("round") == round_no and r.get("finished")]
            if done:
                continue
            pending = next((r for r in rows if r.get("role") == role and r.get("round") == round_no), None)
            summary = run_once(benchmark, branch_id, pending.get("run_id") if pending else None,
                               poll_sec=poll_sec, max_wait_sec=max_wait_sec, lock_wait_sec=lock_wait_sec, outage_wait_sec=outage_wait_sec)
            row = {"role": role, "round": round_no, "branch_id": branch_id, **describe(summary, index)}
            pack = row.pop("pack", None)
            if pack is not None:
                write_json(test_dir / f"{role}-{round_no}.json", pack)
                row["pack"] = f"{role}-{round_no}.json"
            if pending:
                rows[rows.index(pending)] = row
            else:
                rows.append(row)
            write_json(path, rows)
            if summary.get("timed_out"):
                return rows
    return rows


def with_behavior(test_dir: Path, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给缺行为特征的试次行补上它（从同目录的证据包里读），就地修改并返回。

    早期写出的 trials.json 没有带行为特征；结算规则后来加了两臂行为比较，重算时从这里补。
    """
    for row in rows:
        if row.get("behavior") or not row.get("pack"):
            continue
        try:
            pack = read_json(Path(test_dir) / str(row["pack"]))
        except (OSError, ValueError):
            continue
        row["behavior"] = {k: (pack.get("behavior") or {}).get(k) for k in BEHAVIOR_KEYS}
    return rows


def clean_scores(rows: list[dict[str, Any]], role: str) -> dict[int, float]:
    """某一臂每一轮的有效成绩 {轮次: 分数}；噪声、超时、没成绩的轮次不在这里。"""
    return {r["round"]: float(r["reward"]) for r in rows
            if r.get("role") == role and r.get("clean") and isinstance(r.get("reward"), (int, float))}
