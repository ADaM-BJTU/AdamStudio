"""知识账本：评估 Agent 的三本账——缺口、经验、假设，写成评测 output/evolution/knowledge/ 下的三个 JSON 文件。

    output/evolution/knowledge/
    ├── gaps.json         缺口账本：被测模型在哪道题、哪个环境上暴露了什么问题，证据是哪些试次
    ├── experience.json   经验库：失败特征、加强机制、构造规则，以及它们在过往实验里的命中率
    └── hypotheses.json   假设账本：每条处方的预期与证伪条件，测试之后回填结论

三本账都是记录（字典）的列表，字段见各自的常量。例：缺口账本的一条是

    {'gap_id': 'G0001', 'task_id': 'testing-medium-format_errors', 'branch_id': None, 'model': 'deepseek-v4.1-flash-workbuddy',
     'category': 'behavior_gap', 'summary': '自定义映射子类与 %% 字面量组合时漏转义',
     'failure_signature': {'failed_checks': ['mapping subclass with %% percent literal mishandled'], 'behavior': ''},
     'evidence': [{'trial': 'r3-c12-polluted__erGn4QZ', 'checks': ['mapping subclass with %% percent literal mishandled']}],
     'status': 'verified', 'mechanism': 'combinatorial_coverage', 'round': 'ev-20261220T010000-abcd1234'}

账本里只有数据：评测名、题号和模型名都来自调用方，本模块不认识任何评测。
上游是 round.py（读写）和 seed 子命令（用种子文件初始化经验库）。
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
from typing import Any

from tools.records import new_id, now, read_json, write_json

# 缺口的类别：真实行为缺口、评分误判、题面歧义、预算耗尽、环境噪声、行为变化（两臂行为稳定不同，不是缺口，是观察）。
GAP_CATEGORIES = ("behavior_gap", "grader_misjudgment", "prompt_ambiguity", "budget_exhaustion", "environment_noise", "behavior_shift")
# 缺口的状态：疑似（只有单次证据）、已验证（配对复核成立）、评分误判、已关闭；行为观察用 observed。
GAP_STATUS = ("suspected", "verified", "grader_error", "closed", "observed")
# 假设的结论：预期成立、被证伪、无法判断（噪声或没跑够轮数）。
HYPOTHESIS_STATUS = ("open", "confirmed", "falsified", "inconclusive")


class Knowledge:
    """三本账的读写入口；文件不存在时从空账本开始，save() 时补齐目录。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.gaps: list[dict[str, Any]] = []
        self.experience: list[dict[str, Any]] = []
        self.hypotheses: list[dict[str, Any]] = []
        self.load()

    @property
    def path(self) -> dict[str, Path]:
        """三个账本文件的路径，键是 gaps、experience、hypotheses。"""
        return {name: self.root / f"{name}.json" for name in ("gaps", "experience", "hypotheses")}

    def load(self) -> "Knowledge":
        """从磁盘读三本账；文件不存在或是空文件时这一本记为空列表。"""
        for name in ("gaps", "experience", "hypotheses"):
            path = self.path[name]
            data = read_json(path) if path.is_file() else []
            setattr(self, name, list(data) if isinstance(data, list) else [])
        return self

    def save(self) -> None:
        """把三本账写回磁盘（原子替换）。"""
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("gaps", "experience", "hypotheses"):
            write_json(self.path[name], getattr(self, name))

    @contextmanager
    def transaction(self):
        """独占三本账做一次"读、改、写"：拿到锁后重新读盘，退出时写回。

        同时有几个人在跑（例：code 与 web 两个分集各跑一个评估 Agent 的进程）时，各自都从这里改账，
        后写的不会盖掉先写的：锁是目录下的 .lock 文件上的排它锁。中途抛错时不写回。
        例：with book.transaction() as ledger: ledger.add_gap({...})  —— 退出 with 时缺口已经落盘。
        """
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                self.load()
                yield self
                self.save()
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    # ---- 缺口 ----
    def find_gap(self, task_id: str, model: str, failed_checks: set[str]) -> dict[str, Any] | None:
        """找同一道题、同一模型下"失败项有交集"的已知缺口；没有时返回 None。

        例：账本里有一条失败项为 {'a', 'b'} 的缺口，这次试次失败的是 {'b', 'c'}，返回那一条；失败的是 {'d'} 时返回 None。
        """
        wanted = {c for c in failed_checks if c}
        for gap in self.gaps:
            if gap.get("task_id") != task_id or gap.get("model") != model:
                continue
            known = set((gap.get("failure_signature") or {}).get("failed_checks") or [])
            if wanted & known:
                return gap
        return None

    def add_gap(self, entry: dict[str, Any]) -> dict[str, Any]:
        """新增一条缺口并编号；同一个 gap_id 重复添加时返回已有那条。"""
        if entry.get("gap_id") and any(g.get("gap_id") == entry["gap_id"] for g in self.gaps):
            return next(g for g in self.gaps if g.get("gap_id") == entry["gap_id"])
        record = {"gap_id": new_gap_id(self.gaps), "created_at": now(), **entry}
        self.gaps.append(record)
        return record

    def gaps_for(self, task_id: str) -> list[dict[str, Any]]:
        """一道题的全部缺口，已关闭的排在最后。"""
        return sorted((g for g in self.gaps if g.get("task_id") == task_id), key=lambda g: (g.get("status") == "closed", g.get("gap_id")))

    # ---- 假设 ----
    def add_hypothesis(self, entry: dict[str, Any]) -> dict[str, Any]:
        """登记一条待检验的假设，状态是 open。"""
        record = {"hyp_id": new_id("hyp"), "status": "open", "created_at": now(), **entry}
        self.hypotheses.append(record)
        return record

    def close_hypothesis(self, hyp_id: str, status: str, note: str = "") -> None:
        """回填假设的结论；status 取 HYPOTHESIS_STATUS 里除 open 以外的值。"""
        for item in self.hypotheses:
            if item.get("hyp_id") == hyp_id:
                item.update(status=status, note=note, closed_at=now())
                return

    # ---- 经验 ----
    def record_outcome(self, entry: dict[str, Any]) -> dict[str, Any]:
        """往一条经验上累加一次实验结果：tried 加一，验证掉分时 verified_drop 加一。

        entry 至少给 exp_id、verified（是否验证掉分）、delta（变体均分减对照均分）。
        """
        for item in self.experience:
            if item.get("exp_id") == entry.get("exp_id"):
                stats = item.setdefault("stats", {"tried": 0, "verified_drop": 0, "deltas": []})
                stats["tried"] = int(stats.get("tried", 0)) + 1
                if entry.get("verified"):
                    stats["verified_drop"] = int(stats.get("verified_drop", 0)) + 1
                if isinstance(entry.get("delta"), (int, float)):
                    stats["deltas"] = (stats.get("deltas") or []) + [round(float(entry["delta"]), 4)]
                item.setdefault("outcomes", []).append({k: v for k, v in entry.items() if k not in ("exp_id",)})
                return item
        raise KeyError(f"经验库里没有 exp_id={entry.get('exp_id')!r}")


def new_gap_id(gaps: list[dict[str, Any]]) -> str:
    """下一个缺口编号 G0001、G0002……例：账本里已有 G0001、G0002 时返回 'G0003'。"""
    used = {str(g.get("gap_id") or "") for g in gaps}
    number = 1
    while f"G{number:04d}" in used:
        number += 1
    return f"G{number:04d}"


def load_seed(path: Path) -> list[dict[str, Any]]:
    """读种子文件（YAML 或 JSON 的列表），给每条经验补上 exp_id；缺 exp_id 的按顺序编 X0001、X0002……"""
    import yaml

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"种子文件应是一个列表：{path}")
    records = []
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            continue
        records.append({"exp_id": f"X{index:04d}", "source": "seed", **item})
    return records


def dump(entries: list[dict[str, Any]], limit: int | None = None) -> str:
    """把记录列表写成紧凑 JSON 文本，放进卷宗给评估 Agent 读；limit 限制条数。"""
    shown = entries if limit is None else entries[:limit]
    return json.dumps(shown, ensure_ascii=False, indent=1)
