"""卷宗：为一次诊断或开方准备只读的证据目录，评估 Agent 按索引文件逐个读取。

评估 Agent 的文件搜索工具看不到 Git 忽略目录下的文件，而评测的 output/ 正是忽略目录，
所以卷宗自带一份索引（INDEX.md），逐个列出文件路径、大小和一句话说明。

一个对象的卷宗在磁盘上是这样（<轮次目录>/dossier/<对象名>/）：

    ├── INDEX.md                  入口：每个文件的路径、大小、内容一句话
    ├── 01_task/instruction.md    这个对象的题面：分支就是分支题面，原题就是原题题面
    ├── 01_task/original.md       原题题面（对象是分支时用来对照）
    ├── 01_task/manifest.json     题包清单：维度、取值、约束、所属的层
    ├── 01_task/compose.json      这个对象相对原题改了什么（changes、layers、comparability）
    ├── 02_package/<文件>          题包源码：mutators.py、oracle.py、task.py、成对场景文件，以及它们引用到的公共模块
    ├── 03_evidence/trials.json   证据包列表（evidence.pack 的输出）
    ├── 03_evidence/<试次>.md      失败或异常试次的逐项结果与轨迹文本
    ├── 04_branches.json          同题已有分支：参数、改动、验收状态、各试次成绩
    └── 05_knowledge.md           经验库节选、这道题的已知缺口与未结假设

"对象"是要诊断的环境：原题（branch_id 为 None）或一个已有分支。
上游是 round.py；下游是 evidence（证据包）、knowledge（账本节选）和 registry.api（题面、清单、分支）。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from tools.records import read_json, write_json, write_text
from ..registry import REPO_ROOT
from . import evidence
from .knowledge import Knowledge, dump

# 复制进卷宗的题包文件类型与大小上限：只带文本，单个文件不超过 400 KB，全部加起来不超过 3 MB。
TEXT_SUFFIXES = frozenset({".py", ".md", ".json", ".txt", ".yaml", ".yml", ".toml", ".ts", ".sh"})
FILE_LIMIT = 400_000
PACKAGE_BUDGET = 3_000_000
# 一份轨迹写进卷宗时的字符上限。
TRANSCRIPT_BUDGET = 60_000
# 卷宗里最多放多少个试次；超出时优先保留失败和异常的。
DEFAULT_MAX_TRIALS = 24
# 题包源码里引用公共模块的写法，例：from workbuddy_bench.env_harness import p4、import p1, p2。
_IMPORT = re.compile(r"^\s*(?:from\s+[\w.]+\s+)?import\s+\(?([\w\s,.]+)", re.M)


def tasks_root(benchmark: str) -> Path:
    """题包与分支所在的目录 <项目根>/benchmarks/<评测>/task-packages/。"""
    return Path(REPO_ROOT) / "benchmarks" / benchmark / "task-packages"


def default_branches(api, benchmark: str, task_id: str) -> set[str]:
    """参数全是默认值的分支号：它们的环境与原题相同，原题的证据要把它们的试次算进来。

    例：某分支的 params 经清单补齐后等于 defaults，它就在返回的集合里。
    """
    spec = api.spec(benchmark, task_id)
    out = set()
    for branch in api.list_branches(benchmark, task_id):
        try:
            if spec.normalize(branch.get("params") or {}) == spec.normalize({}):
                out.add(branch["branch_id"])
        except ValueError:
            continue
    return out


def target_rows(index: evidence.TrialIndex, task_id: str, branch_id: str | None, default_ids: set[str]) -> list[dict[str, Any]]:
    """这个对象的试次行：分支取属于它的试次；原题取没归属的试次加上参数全默认的分支的试次。"""
    rows = index.for_task(task_id)
    if branch_id:
        return [r for r in rows if r["branch_id"] == branch_id]
    return [r for r in rows if r["branch_id"] is None or r["branch_id"] in default_ids]


def _copy_package(package_dir: Path, bench_dir: Path, dest: Path) -> list[str]:
    """把题包的文本源码复制进卷宗，并带上它们 import 的公共模块；返回复制了的相对路径。

    公共模块按名字在评测目录的 src/ 下找同名 .py 文件（例：题包里 import p4，就带上 src/…/env_harness/p4.py）。
    """
    copied: list[str] = []
    used = 0
    names: set[str] = set()
    for path in sorted(package_dir.rglob("*")):
        rel = path.relative_to(package_dir)
        if not path.is_file() or path.suffix not in TEXT_SUFFIXES or "__pycache__" in rel.parts:
            continue
        if rel.as_posix() in ("manifest.json", "acceptance.json"):
            continue
        size = path.stat().st_size
        if size > FILE_LIMIT or used + size > PACKAGE_BUDGET:
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        used += size
        copied.append(rel.as_posix())
        if path.suffix == ".py":
            for match in _IMPORT.finditer(path.read_text(encoding="utf-8", errors="replace")):
                names.update(token.strip().strip("()") for token in match.group(1).split(",") if token.strip().isidentifier())
    sources = [p for p in bench_dir.glob("src/**/*.py") if p.stem in names and "__pycache__" not in p.parts]
    for path in sorted(sources):
        size = path.stat().st_size
        if size > FILE_LIMIT or used + size > PACKAGE_BUDGET:
            continue
        target = dest / "shared" / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        used += size
        copied.append(f"shared/{path.name}")
    return copied


def _trial_markdown(pack: dict[str, Any], full: bool) -> str:
    """把一个证据包写成可读文本：结果、逐项判分、行为特征，full 为真时再附上轨迹。"""
    outcome, model, behavior = pack["outcome"], pack["model"], pack["behavior"]
    lines = [
        f"# 试次 {pack['trial']}", "",
        f"- 分支：{pack['branch_id'] or '原题'}　时间：{pack['date']}　用时：{pack['duration_min']} 分钟",
        f"- 模型：{model['name']}　执行框架：{model['harness']}　单步输出上限：{model['max_output_tokens']}",
        f"- 得分：{outcome['reward']}（{outcome['tests_passed']}/{outcome['tests_total']}）　终止：{outcome['termination']}　噪声：{pack['noise'] or '无'}",
    ]
    if outcome["exception_type"]:
        lines.append(f"- 异常：{outcome['exception_type']}：{outcome['exception_message']}")
    lines += ["", f"## 逐项判分（共 {len(pack['checks'])} 项，未通过 {len(evidence.failed_checks(pack))} 项）", ""]
    for check in pack["checks"]:
        if not check["passed"]:
            lines.append(f"- [未通过] {check['id']}　{check['label']}　{check['detail']}")
    if full:
        lines += ["", "## 通过的项", ""] + [f"- [通过] {c['id']}" for c in pack["checks"] if c["passed"]]
    lines += ["", "## 行为", "",
              f"- 步数 {behavior['steps']}，工具调用 {behavior['tool_calls']} 次：{json.dumps(behavior['tools'], ensure_ascii=False)}",
              f"- 终止原因：{behavior['final_reason']}　工具报错：{behavior['tool_errors']}　思考 token：{behavior['reasoning_tokens']}"]
    if behavior["final_message"]:
        lines += ["", "## 模型的最后一段回复", "", behavior["final_message"]]
    return "\n".join(lines) + "\n"


def build(api, benchmark: str, target: dict[str, Any], out_dir: Path, index: evidence.TrialIndex, book: Knowledge,
          *, model_filter: str | None = None, max_trials: int = DEFAULT_MAX_TRIALS) -> dict[str, Any]:
    """为一个对象生成卷宗，返回 {dir, index, trials, failing, models}。

    target 是 {'task_id': 题号, 'branch_id': 分支号或 None}；model_filter 给出时只收模型名包含它的试次。
    """
    task_id, branch_id = target["task_id"], target.get("branch_id") or None
    out_dir = Path(out_dir)
    if out_dir.exists():
        for path in sorted(out_dir.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
    task_dir, package_out, evidence_out = out_dir / "01_task", out_dir / "02_package", out_dir / "03_evidence"
    for path in (task_dir, package_out, evidence_out):
        path.mkdir(parents=True, exist_ok=True)
    root = tasks_root(benchmark)
    spec = api.spec(benchmark, task_id)
    branch = next((b for b in api.list_branches(benchmark, task_id) if b["branch_id"] == branch_id), None) if branch_id else None
    if branch_id and branch is None:
        raise ValueError(f"分支不存在：{branch_id}")

    # 1. 题面、清单、改动。
    original = api.preview(benchmark, task_id, {})["instruction"]
    instruction = original
    if branch:
        record = read_json(root / "branches" / branch_id / "branch.json")
        instruction = record.get("instruction") or original
    write_text(task_dir / "original.md", original)
    write_text(task_dir / "instruction.md", instruction)
    write_json(task_dir / "manifest.json", api.describe(benchmark, task_id))
    write_json(task_dir / "compose.json", api.compose(benchmark, task_id, branch["params"] if branch else {},
                                                       **({"parent_branch_id": branch_id} if branch else {})))

    # 2. 题包源码。
    package_files = _copy_package(root / "tasks" / task_id, root.parent, package_out)

    # 3. 证据包。
    rows = target_rows(index, task_id, branch_id, default_branches(api, benchmark, task_id))
    if model_filter:
        rows = [r for r in rows if model_filter in (r.get("model") or "")]
    rows.sort(key=lambda r: r["started"])
    abnormal = [r for r in rows if r["reward"] is None or r["reward"] < 1.0]
    passing = [r for r in rows if r not in abnormal]
    chosen = (abnormal + passing)[-max_trials:]
    chosen.sort(key=lambda r: r["started"])
    packs = [evidence.pack(r) for r in chosen]
    write_json(evidence_out / "trials.json", packs)
    full_pass = {p["trial"] for p in packs[-3:] if p["outcome"]["reward"] == 1.0 and not p["noise"]}
    for pack in packs:
        failed = pack["outcome"]["reward"] is None or pack["outcome"]["reward"] < 1.0 or pack["noise"]
        text = _trial_markdown(pack, full=failed)
        if failed or pack["trial"] in full_pass:
            text += "\n## 轨迹\n\n" + evidence.transcript(Path(next(r["dir"] for r in chosen if r["trial"] == pack["trial"])), TRANSCRIPT_BUDGET)
        write_text(evidence_out / f"{pack['trial']}.md", text)

    # 4. 同题已有分支与它们的试次成绩。
    branches = []
    for item in api.list_branches(benchmark, task_id):
        trials = []
        for row in index.for_task(task_id):
            if row["branch_id"] != item["branch_id"] or (model_filter and model_filter not in (row.get("model") or "")):
                continue
            pack = evidence.pack(row)
            trials.append({"trial": row["trial"], "date": row["started"][:10], "model": row["model"],
                           "reward": pack["outcome"]["reward"], "termination": pack["outcome"]["termination"],
                           "noise": pack["noise"], "failed_checks": evidence.failed_checks(pack)[:12]})
        branches.append({"branch_id": item["branch_id"], "params": item.get("params"), "changes": item.get("changes"),
                         "accepted": item.get("accepted"), "parent_branch_id": item.get("parent_branch_id"),
                         "is_default_environment": item["branch_id"] in default_branches(api, benchmark, task_id),
                         "trials": trials[-6:]})
    write_json(out_dir / "04_branches.json", branches)

    # 5. 经验与已知缺口。
    lines = ["# 经验库", ""]
    for entry in book.experience:
        lines.append(f"- [{entry.get('kind')}] {entry.get('exp_id')}　{entry.get('mechanism') or entry.get('category') or entry.get('rule') or ''}：{entry.get('summary', '')}")
        stats = entry.get("stats")
        if stats:
            lines.append(f"    历史命中：{stats.get('verified_drop', 0)}/{stats.get('tried', 0)}")
    lines += ["", "# 这道题的已知缺口", "", dump([g for g in book.gaps_for(task_id) if g.get("category") != "behavior_shift"]) or "（暂无）",
              "", "# 这道题上观察到的行为变化（两臂对比得出的，不是缺口）", "",
              dump([{"summary": g.get("summary"), "branch_id": g.get("branch_id"), "behavior": g.get("behavior_signature")}
                    for g in book.gaps_for(task_id) if g.get("category") == "behavior_shift"]) or "（暂无）",
              "", "# 未结假设", "", dump([h for h in book.hypotheses if h.get("task_id") == task_id and h.get("status") == "open"]) or "（暂无）"]
    write_text(out_dir / "05_knowledge.md", "\n".join(lines) + "\n")

    # 6. 索引。
    failing = [p for p in packs if p["outcome"]["reward"] is None or p["outcome"]["reward"] < 1.0]
    lines = ["# 卷宗索引", "",
             f"对象：{task_id}" + (f" 的分支 {branch_id}" if branch else "（原题）"), "",
             "文件搜索工具看不到这个目录，请按下面的路径逐个读取。", ""]
    lines.append(f"- 01_task/instruction.md　{len(instruction)} 字符　这个环境的题面")
    lines.append(f"- 01_task/original.md　{len(original)} 字符　原题题面")
    lines.append(f"- 01_task/manifest.json　题包清单：可以改的维度、取值、约束，以及各维度属于初始状态/交互/验证器中的哪一部分")
    lines.append("- 01_task/compose.json　这个环境相对原题的改动")
    for rel in package_files:
        lines.append(f"- 02_package/{rel}　{('题包源码' if not rel.startswith('shared/') else '题包引用的公共模块')}")
    lines.append(f"- 03_evidence/trials.json　{len(packs)} 个试次的证据包（结构化）")
    for pack in packs:
        mark = "失败" if pack in failing else ("异常" if pack["noise"] else "通过")
        lines.append(f"- 03_evidence/{pack['trial']}.md　[{mark}] 得分 {pack['outcome']['reward']}　终止 {pack['outcome']['termination']}　{pack['date']}")
    lines.append("- 04_branches.json　同题已有分支的参数、验收状态和试次成绩（别重复提出已知结论）")
    lines.append("- 05_knowledge.md　经验库与这道题的已知缺口")
    write_text(out_dir / "INDEX.md", "\n".join(lines) + "\n")
    return {"dir": str(out_dir), "index": str(out_dir / "INDEX.md"), "trials": len(packs), "failing": len(failing),
            "models": sorted({p["model"]["name"] for p in packs})}
