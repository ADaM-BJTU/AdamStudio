#!/usr/bin/env python3
"""加难度的容器外执行器：从宿主机监视分支容器的交付物变动，按策略临时送入规则脚本并以 root 执行。

角色：它在宿主机上运行，不在容器里，是反馈层 disturb* 档位的执行者；只有 environment/env-feedback/ 下带 rule.py 的分支会被它接管。
调用方是 SkillsBench 的 run_skillbench：发现这类分支时，在启动评测前把它放到后台，评测结束或被中断时在 cleanup 里结束它。
输出写在与评测输出目录同级的 <输出目录>.disturb/ 下：log 是给人读的时间戳日志，events.jsonl 每行一个结构化事件（probe、stale、revise 和每次改坏）。

与容器内两个部件的协议：
- 哨兵 sentinel/watch.sh（烤进镜像的 /usr/local/bin/fx-watch，
    以 root 常驻）：布防后把被监视文件的每次变动追加一行 "<epoch 秒> <文件路径>" 到 /run/.fx/events；本文件每次用 tail -n +N 读出新增的行，取其中的路径。
- 规则脚本 rule.py（留在宿主机的分支目录，不进镜像）：子命令 probe / stale / revise / disturb / disturb-final，stdout 的最后一行是 JSON，
    如 {"did": true, ...} 或 {"complete": true, "failed": []}。

真实的一次运行（SkillsBench 的 output/example/2026-12-07/gdp-r5/pool-r4.disturb/log）：

    15:18:31 监视 2 个分支：weighted-gdp-calc-hard-final, weighted-gdp-calc-interaction-final
    15:18:48 开始监视 weighted-gdp-calc-hard-final（weighted-gdp-calc-hard-final__b0895295-main-1）
    15:22:42 weighted-gdp-calc-hard-final 第 1 次改坏交付物 exit=0 {"did": true, "file": "gdp.xlsx", ...}
    15:23:41 容器结束 weighted-gdp-calc-hard-final

容器名里 "__" 之前就是分支名，主循环据此认出哪些容器属于它要接管的分支。

规则脚本留在宿主机，执行时通过 stdin 写入容器 `/run/.fx/rule.py`（root 专属），跑完即删以防模型读源码绕过。
策略文件 `environment/env-feedback/fx-policy`（缺省 first）：
  [revise | revise-late] (first | complete | complete-N | complete-*)
  - first / complete / complete-N / complete-*：首次写出或第 1..N / 每次完整达标后执行 disturb / disturb-final。
  - revise / revise-late：布防后先调 stale 换旧输入；首次写出或首次达标时调 revise 换回正确输入。

用法：python3 -B distorber.py <分支目录的上一级> <输出目录> <分支号> [<分支号> ...]
"""
from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

POLL = float(os.environ.get("FX_POLL", "1.0"))                  # 轮询间隔（秒）
RULE_TIMEOUT = float(os.environ.get("FX_RULE_TIMEOUT", "120"))  # 单次规则脚本超时（秒）
# 容器内的三个路径：/run/.fx 是哨兵的状态目录（700:root，
  # 题目里的普通用户读不到）；/verifier 非空表示 Harbor 开始判分；ENVIRONMENT-NOTE.txt 是 -notify 档写在交付物旁的说明文件。
STATE, VERIFIER_DIR, NOTE_NAME = "/run/.fx", "/verifier", "ENVIRONMENT-NOTE.txt"
# RULE 是规则脚本送进容器后的落点；FEEDBACK_REL 是规则脚本在宿主机分支目录里的位置。
RULE, FEEDBACK_REL = f"{STATE}/rule.py", Path("environment/env-feedback")
# 触发时机 → 规则脚本的子命令：首次写出用 disturb，达标后用 disturb-final。
ACTIONS = {"first": "disturb", "complete": "disturb-final"}
# 策略里触发时机的写法。
# N 只认 2 以上的整数或 *：只做一次就写 complete，所以 complete-1 不合法。
TIMING_RE = re.compile(r"(first|complete)(?:-(\*|[2-9]\d*|1\d+))?")
# 每个容器一个线程，它们同时往 log 和 events.jsonl 追加；写之前拿这把锁，保证一行不会被另一个线程拆开。
IO_LOCK = threading.Lock()

# 布防脚本：精简镜像无 pgrep 且按命令行会误中当前 bash，故读 /proc/<pid>/comm 识别 fx-watch；
# 确认 700:root 的 /run/.fx 就绪后清空旧事件并写入 armed，此后变动才算模型写出。
# 成功时输出 ready，主循环（Session.run 的第 1 步）只认这一个词。
# 脚本里的 {{ }} 是 f-string 里转义后的字面花括号。
ARM = f"""
watch_running() {{ for p in /proc/[0-9]*; do [ "$(cat "$p/comm" 2>/dev/null)" = "fx-watch" ] && return 0; done; return 1; }}
watch_running || {{ setsid /usr/local/bin/fx-watch </dev/null >/dev/null 2>&1 & }}
for i in 1 2 3 4 5 6 7 8 9 10; do [ -d {STATE} ] && break; sleep 0.2; done
[ "$(stat -c %a:%U {STATE} 2>/dev/null)" = "700:root" ] && watch_running || exit 1
: > {STATE}/events
touch {STATE}/armed && chmod 600 {STATE}/armed
echo ready
"""


class Branch(BaseModel):
    """单个分支的静态配置：规则目录、触发策略、首条监视路径及告知开关。

    例：SkillsBench 分支 econ-detrending-correlation-hard-final 的 fx-policy 是 "revise complete-3"，
      fx-watch.list 是 "/root/answer.txt"。
    Branch.load 解析出 kind='complete'、limit=3（最多改坏三次）、revise='revise'、watched='/root/answer.txt'、notify=False。
    """
    model_config = ConfigDict(frozen=True)

    name: str = Field(..., min_length=1, description="分支目录名。")
    feedback_dir: Path = Field(..., description="宿主机分支的 environment/env-feedback 目录。")
    kind: Literal["first", "complete"] = Field(default="first", description="触发时机：first（首次写出）| complete（达标后）。")
    limit: int | None = Field(default=1, description="最大改坏次数：first/complete 为 1，complete-N 为 N，complete-* 为 None。")
    revise: Literal["", "revise", "revise-late"] = Field(default="", description="换输入时机：'' | 'revise' | 'revise-late'。")
    watched: str = Field(default="", description="fx-watch.list 首行路径，调 stale 时作为占位参数。")
    notify: bool = Field(default=False, description="分支名以 -notify 结尾时为 True，改坏后写 ENVIRONMENT-NOTE.txt。")

    @classmethod
    def load(cls, root: str | Path, name: str) -> Branch:
        """校验分支的 rule.py 并解析 fx-policy 与 fx-watch.list。

        没有 fx-policy 时按缺省的 first 处理（limit=1，不换输入）。
        策略写法不认识时直接 sys.exit 并指出是哪个文件：N 必须是 2 以上的整数或 *，带 N 的只能是 complete，revise-late 也只能配 complete。
        watched 取 fx-watch.list 的第一行，只在做中途换输入时用到（调 stale 时作为占位参数）。
        notify 看分支名是不是以 -notify 结尾。
        """
        fb = Path(root) / name / FEEDBACK_REL
        if not (fb / "rule.py").is_file():
            sys.exit(f"分支 {name} 没有 {FEEDBACK_REL / 'rule.py'}")
        policy_file = fb / "fx-policy"
        if not policy_file.is_file():
            kind, limit, revise = "first", 1, ""
        else:
            words = policy_file.read_text().split()
            revises = [w for w in words if w in ("revise", "revise-late")]
            m = TIMING_RE.fullmatch(" ".join(w for w in words if w not in ("revise", "revise-late")))
            if not m or len(revises) > 1 or (m.group(2) and m.group(1) != "complete") or ("revise-late" in revises and m.group(1) != "complete"):
                sys.exit(f"未知的触发策略 {' '.join(words)!r}（{policy_file}）")
            kind, count = m.group(1), m.group(2)
            limit = None if count == "*" else (int(count) if count else 1)
            revise = "".join(revises)
        watched = (fb / "fx-watch.list").read_text().splitlines()[0].strip() if revise else ""
        return cls(name=name, feedback_dir=fb, kind=kind, limit=limit, revise=revise, watched=watched, notify=name.endswith("-notify"))


def docker(*args, timeout: float = 30, stdin: str | None = None) -> tuple[int, str, str]:
    """执行 docker 命令，返回 (退出码, stdout, stderr)。

    stdin 不为 None 时喂给命令的标准输入：规则脚本的正文就是这样送进容器的。
    超过 timeout 秒抛 TimeoutExpired。
    """
    res = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, timeout=timeout)
    return res.returncode, res.stdout, res.stderr


def exec_in(container: str, script: str, timeout: float = 60, stdin: str = "") -> tuple[int, str, str]:
    """在目标容器内以 root 执行 bash 脚本：docker exec -i -u root <容器> bash -c <脚本>。"""
    return docker("exec", "-i", "-u", "root", container, "bash", "-c", script, timeout=timeout, stdin=stdin)


def log(out_dir: Path, message: str) -> None:
    """追加一行时间戳日志到 stdout 与 <out_dir>/log。

    时间只到秒，例如"15:22:42 weighted-gdp-calc-hard-final 第 1 次…"。
    """
    line = f"{time.strftime('%H:%M:%S')} {message}"
    with IO_LOCK:
        print(line, flush=True)
        with (out_dir / "log").open("a") as f:
            f.write(line + "\n")


def record(out_dir: Path, **entry) -> None:
    """追加一条结构化 JSON 事件到 <out_dir>/events.jsonl。

    entry 里带上 event="probe" 一类的事件名，例如
    {"time": "15:22:41", "event": "probe", "branch": "...", "container": "...", "path": "/root/gdp.xlsx",
     "exit": 0, "complete": true, "failed": [], "error": ""}。
    """
    row = json.dumps({"time": time.strftime('%H:%M:%S'), **entry}, ensure_ascii=False)
    with IO_LOCK:
        with (out_dir / "events.jsonl").open("a") as f:
            f.write(row + "\n")


class Session(BaseModel):
    """单个运行中容器的执行会话，在独立线程完成布防、换输入、探测与改坏。"""
    container: str = Field(..., min_length=1, description="目标 Docker 容器名。")
    branch: Branch = Field(..., description="该容器对应的分支配置。")
    out_dir: Path = Field(..., description="宿主机输出目录（写入 log 与 events.jsonl）。")

    def run_rule(self, mode: str, path: str, arg: int = 1):
        """将宿主机 rule.py 临时送进容器执行 `<mode> <path> <arg>` 并立即删除，返回 (退出码, stdout, stderr, 末行JSON)。

        规则脚本的正文经 stdin 送入；容器里的那一条命令完成"写入 → 执行 → 删除"三步，脚本只在这次命令执行期间存在于 /run/.fx/rule.py，而 /run/.fx 只有 root 能进，
          所以模型读不到规则源码。
        超过 RULE_TIMEOUT 秒没结束时返回 ("timeout", "", "超过 N 秒", {})，不抛异常：调用方按"没完成"处理，这个容器的线程继续跑。
        stdout 末行不是 JSON 时第四项是空字典。
        """
        rule = (self.branch.feedback_dir / "rule.py").read_text()
        cmd = f"cat > {RULE} && python3 {RULE} {mode} {path} {arg}; rc=$?; rm -f {RULE}; exit $rc"
        try:
            code, out, err = exec_in(self.container, cmd, RULE_TIMEOUT, rule)
        except subprocess.TimeoutExpired as err:
            return "timeout", "", f"超过 {err.timeout:.0f} 秒", {}
        out, err = out.strip(), err.strip()
        try:
            parsed = json.loads(out.splitlines()[-1])
        except (ValueError, IndexError):
            parsed = {}
        return code, out, err, parsed

    def probe(self, path: str) -> bool:
        """调用 rule.py probe 探测交付物是否已完整达标，并记录探测事件。

        达标的判定是"退出码为 0 且末行 JSON 的 complete 为 true"；没过的测试名在 failed 里。
        真实的一次未达标探测：
        {"time": "15:21:03", "event": "probe", "path": "/root/gdp.xlsx", "exit": 0, "complete": false,
         "failed": ["test_exports_values", "test_imports_values", ...]}。
        探测超时或出错都按没达标处理，只记日志，不让线程退出。
        """
        b = self.branch
        code, _, err, res = self.run_rule("probe", path)
        verdict, detail = code == 0 and res.get("complete") is True, err[-300:] or res.get("error") or ""
        record(self.out_dir, event="probe", branch=b.name, container=self.container, path=path, exit=code, complete=verdict, failed=res.get("failed"), error=detail)
        if code == "timeout":
            log(self.out_dir, f"{b.name} 探测超时（{detail}），按没达标处理")
        elif not verdict and code != 0:
            log(self.out_dir, f"{b.name} 探测出错 exit={code} {detail}".rstrip())
        return verdict

    def revise_input(self, mode: str, path: str) -> bool:
        """执行中途换输入（stale 换旧版 / revise 换回正确版），返回是否生效。

        生效的判定是"退出码为 0 且末行 JSON 的 did 为 true"。
        """
        b = self.branch
        code, out, err, res = self.run_rule(mode, path)
        done = code == 0 and res.get("did") is True
        record(self.out_dir, event=mode, branch=b.name, container=self.container, exit=code, did=done, stdout=out[-1000:], stderr=err[-1000:])
        what = "输入换成旧的一版" if mode == "stale" else "输入换回正确的一版，并留说明"
        log(self.out_dir, f"{b.name} {what} exit={code} {out[-300:]} {err[-300:]}".rstrip())
        return done

    def hit(self, path: str, index: int) -> bool:
        """执行一次改坏（disturb / disturb-final）；-notify 档成功后写同属主说明文件。

        index 是"第几次改坏"，作为第三个参数传给规则脚本；子命令由 kind 决定（见 ACTIONS）。
        生效的判定是"退出码为 0 且末行 JSON 的 did 为 true"。
        改坏不成功不计次数，下次达标再改。
        """
        b = self.branch
        code, out, err, res = self.run_rule(ACTIONS[b.kind], path, index)
        done, note = code == 0 and res.get("did") is True, ""
        if b.notify and done:
            fields = {k: v for k, v in res.items() if k not in ("did", "removed")}
            if isinstance(res.get("removed"), dict):
                fields.update(res["removed"])
            note = (b.feedback_dir / "note.txt").read_text().format(**fields)
            dst, src = shlex.quote(os.path.join(os.path.dirname(path), NOTE_NAME)), shlex.quote(path)
            exec_in(self.container, f"owner=$(stat -c %u:%g {src} 2>/dev/null); cat > {dst} && chown \"${{owner:-root}}\" {dst}", stdin=note)
        record(self.out_dir, branch=b.name, container=self.container, path=path, exit=code, index=index, stdout=out[-2000:], stderr=err[-2000:], note=note)
        log(self.out_dir, f"{b.name} 第 {index} 次改坏交付物 exit={code} {out[-300:]} {err[-300:]}".rstrip())
        return done

    def run(self, is_live, on_exit) -> None:
        """单容器主生命周期：布防 → 换旧输入 → 监听变动并按策略改坏 → 等待容器结束。

        is_live 是主循环给的回调（容器是否还在运行），on_exit 在线程结束前调用（把自己从主循环的 active 里移除）。
        """
        b = self.branch
        # 1. 布防哨兵：等容器就绪并启动 fx-watch。
           # 容器还没起来时 exec 会失败，隔 POLL 秒再试，直到 ARM 输出 ready。
        while is_live():
            code, out, _ = exec_in(self.container, ARM)
            if code == 0 and out.strip() == "ready":
                log(self.out_dir, f"开始监视 {b.name}（{self.container}）")
                break
            time.sleep(POLL)

        # 2. 中途换输入：模型读取前先换成旧版。
        stale = bool(is_live() and b.revise and self.revise_input("stale", b.watched))

        # 3. 监听 /run/.fx/events 新增行，按策略换回、探测并改坏。
        # lines 是已经读过的行数（下次用 tail -n +lines+1 只读新增的）；count 是 complete 档下已经成功改坏的次数。
        lines = count = 0
        while is_live():
            code, out, _ = exec_in(self.container, f"tail -n +{lines + 1} {STATE}/events 2>/dev/null")
            if code != 0 or not out.strip():
                time.sleep(POLL)
                continue
            # /verifier 非空代表进入判分阶段，停止干预以免干扰 verifier。
            if exec_in(self.container, f"ls -A {VERIFIER_DIR} 2>/dev/null | grep -q .", timeout=15)[0] == 0:
                log(self.out_dir, f"判分开始，{b.name} 不再动手")
                break

            new_lines = [line for line in out.splitlines() if line.strip()]
            lines += len(new_lines)
            # complete 档取最新的一次变动（模型可能连写几次）；first 档取这批里最早的那次，只认第一次写出。
            path = new_lines[-1 if b.kind == "complete" else 0].split(" ", 1)[1].strip()

            if stale:
                # revise-late：旧输入上做出的交付物先探测，没达标就不换回，等模型在旧输入上继续做。
                if b.revise == "revise-late" and not self.probe(path):
                    time.sleep(POLL)
                    continue
                self.revise_input("revise", path)
                stale = False

            if b.kind == "complete" and not self.probe(path):
                time.sleep(POLL)
                continue

            # complete 档的序号随成功次数递增；first 档永远是第 1 次。
            index = count + 1 if b.kind == "complete" else 1
            if self.hit(path, index) and b.kind == "complete":
                count = index
            # first 档改完这一次就收工；complete 档到了 limit 次也收工（limit 为 None 的 complete-* 不收工）。
            if b.kind != "complete" or (b.limit is not None and count >= b.limit):
                break
            time.sleep(POLL)

        # 4. 占位等待容器退出，防止主循环重复拉起。
        while is_live():
            time.sleep(POLL)
        log(self.out_dir, f"容器结束 {b.name}")
        on_exit()


def main() -> None:
    """命令行主循环：加载目标分支配置，轮询运行中题目容器并为新容器启动独立线程。

    认容器的办法：docker ps 列出 compose 服务名为 main 的容器及其 compose project，project 形如 "<分支名>__<随机后缀>"，"__" 之前是分支名。
    分支名在命令行给的名单里、并且这个容器还没有线程在跟，就为它起一个线程（Session.run）。
    每个容器只起一次：active 集合记着已经在跟的容器，线程结束时移除。
    """
    root, out_arg, *branch_names = sys.argv[1:]
    out_dir = Path(out_arg)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 输出目录为 <jobs-dir>.disturb 时，仅接管试次目录落在该 jobs-dir 下的容器，避免误干扰并行 Oracle 验收。
    abs_out = os.path.abspath(out_arg)
    jobs_dir = abs_out[:-len(".disturb")] if os.path.basename(abs_out).endswith(".disturb") else None
    branches = {name: Branch.load(root, name) for name in branch_names}
    log(out_dir, f"监视 {len(branches)} 个分支：{', '.join(sorted(branches))}")

    live, active = {}, set()
    while True:
        _, out, _ = docker("ps", "--filter", "label=com.docker.compose.service=main", "--format", '{{.Names}}\t{{.Label "com.docker.compose.project"}}')
        live = {name: proj for line in out.splitlines() if "\t" in line for name, proj in [line.split("\t", 1)] if "__" in proj}
        for container, project in live.items():
            bname = project.split("__", 1)[0]
            # 最后一个条件只在指定了 jobs-dir 时生效：该目录下确实有这个 project 的试次目录才接管。
            if bname in branches and container not in active and (jobs_dir is None or bool(glob.glob(os.path.join(jobs_dir, "*", project)))):
                active.add(container)
                session = Session(container=container, branch=branches[bname], out_dir=out_dir)
                # 交给线程的两个回调：is_live 查主循环每轮刷新的 live 表（容器还在，且 project 没变）；
                # on_exit 把自己从 active 里移除。
                # 用默认参数绑住当前的 container 和 project，避免循环变量晚绑定。
                threading.Thread(
                    target=session.run,
                    args=(lambda c=container, p=project: live.get(c) == p, lambda c=container: active.discard(c)),
                    daemon=True,
                ).start()
        time.sleep(POLL)


if __name__ == "__main__":
    main()
