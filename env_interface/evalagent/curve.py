"""发现与成本曲线：把 discovery_cost.csv 画成"累计成本 → 累计发现"的折线，回答"每多花一美元，多拿到几条信息"。

输入是 settle.write_row 追加的表（每行一次实验），行序就是实验结束的先后。输出两样东西：

- 一张累计表（JSON）：每一行是一次实验之后的累计值——试次成本、试次分钟、评估 Agent 的 token 与分钟、
  累计有信息增量的实验数、累计新缺口、累计行为变化、累计新维度；
- 一张 SVG 折线图（默认写到 output/evolution/discovery_cost.svg）：横轴是累计试次成本（美元），
  三条线分别是累计信息增量、累计新缺口、累计新维度。

横轴用试次成本，不把评估 Agent 的成本折进去：它的 token 数记在表里，但单价随通道变，折算不进来时只列不画。
例：三次实验的 cost_usd 是 0.06、0.31、0.21，informative 是 1、0、1，累计表的后两行是
    {'cost_usd': 0.37, 'informative': 1, …} 和 {'cost_usd': 0.58, 'informative': 2, …}。

上游是 __main__.py 的 curve 子命令；只读 discovery_cost.csv，不调模型。
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from ..registry import REPO_ROOT
from . import evidence

# 记成"新缺口"的信息类型：新发现的行为缺口，和用配对实验证实的评分误判。
NEW_GAP = frozenset({"new_gap", "grader_fix_confirmed"})
# 图里的三条线和它们的颜色。
SERIES = (("informative", "有信息增量的实验", "#1f77b4"), ("gaps", "新缺口", "#d62728"), ("dimensions", "新维度（新取值或新维度过门禁）", "#2ca02c"))


def read_rows(csv_path: Path) -> list[dict[str, Any]]:
    """读发现表，数值列转成数；文件不存在时返回空列表。"""
    if not Path(csv_path).is_file():
        return []
    with Path(csv_path).open(encoding="utf-8", newline="") as src:
        rows = list(csv.DictReader(src))
    out = []
    for row in rows:
        item = dict(row)
        for key in ("informative", "new_dimension", "pairs", "trials", "noisy", "minutes", "cost_usd", "behavior_shifts", "evaluator_minutes"):
            try:
                item[key] = float(row.get(key) or 0)
            except ValueError:
                item[key] = 0.0
        out.append(item)
    return out


def cumulate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把逐次实验的行变成累计行；每行保留原实验的名目，方便对着图看是哪一次实验带来的发现。"""
    out, totals = [], {"cost_usd": 0.0, "minutes": 0.0, "trials": 0.0, "evaluator_minutes": 0.0, "informative": 0, "gaps": 0, "behavior": 0,
                       "dimensions": 0}
    for row in rows:
        totals["cost_usd"] += row["cost_usd"]
        totals["minutes"] += row["minutes"]
        totals["trials"] += row["trials"]
        totals["evaluator_minutes"] += row["evaluator_minutes"]
        totals["informative"] += int(row["informative"] >= 1)
        totals["gaps"] += int(row.get("info_type") in NEW_GAP)
        totals["behavior"] += int(row.get("info_type") == "behavior_shift" or row["behavior_shifts"] > 0)
        totals["dimensions"] += int(row["new_dimension"] >= 1)
        out.append({"round_id": row.get("round_id"), "task_id": row.get("task_id"), "prescription": row.get("prescription"),
                    "info_type": row.get("info_type"), **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in totals.items()}})
    return out


def chart(cumulative: list[dict[str, Any]], out_path: Path, title: str = "发现与成本曲线") -> Path:
    """把累计行画成 SVG 折线图（横轴累计试次成本，纵轴累计次数），写到 out_path 并返回它。

    点的横坐标相同时（成本为 0 的实验）按先后略微错开，免得叠在一起看不见。
    """
    width, height, margin = 760, 400, 64
    plot_w, plot_h = width - 2 * margin, height - 2 * margin - 40
    xs = [row["cost_usd"] for row in cumulative] or [0.0]
    ys = [row[name] for row in cumulative for name, _, _ in SERIES] or [0]
    x_max, y_max = max(xs) or 1.0, max(ys) or 1
    x_jitter = x_max * 0.006

    def x(index: int, value: float) -> float:
        return margin + (value / x_max) * plot_w + index * x_jitter

    def y(value: float) -> float:
        return margin + plot_h - (value / y_max) * plot_h

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="sans-serif" font-size="12">',
             f'<rect width="{width}" height="{height}" fill="white"/>',
             f'<text x="{margin}" y="24" font-size="15">{title}</text>',
             f'<line x1="{margin}" y1="{margin + plot_h}" x2="{margin + plot_w}" y2="{margin + plot_h}" stroke="#999"/>',
             f'<line x1="{margin}" y1="{margin}" x2="{margin}" y2="{margin + plot_h}" stroke="#999"/>']
    for step in range(5):
        value = round(x_max * step / 4, 3)
        px = margin + plot_w * step / 4
        parts.append(f'<text x="{px:.0f}" y="{margin + plot_h + 18}" text-anchor="middle" fill="#555">${value:g}</text>')
    for step in range(int(y_max) + 1):
        parts.append(f'<text x="{margin - 8}" y="{y(step) + 4:.0f}" text-anchor="end" fill="#555">{step}</text>')
    parts.append(f'<text x="{margin + plot_w / 2:.0f}" y="{height - 8}" text-anchor="middle" fill="#333">累计试次成本（美元）</text>')
    for index, (name, label, color) in enumerate(SERIES):
        pts = [(x(i, row["cost_usd"]), y(row[name])) for i, row in enumerate(cumulative)]
        if not pts:
            continue
        path = " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)
        parts.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2"/>')
        for px, py in pts:
            parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.2" fill="{color}"/>')
        parts.append(f'<text x="{margin + 12}" y="{margin + 16 + 18 * index}" fill="{color}">{label}</text>')
    parts.append("</svg>")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return out_path


def summarize(benchmark: str, out_path: Path | None = None) -> dict[str, Any]:
    """读一个评测的发现表，返回 {rows, cumulative, svg, per_dollar}。

    per_dollar 是"每美元拿到几条有信息增量的实验"；没有成本数据（表里全是空值）时是 None。
    """
    root = evidence.evolution_root(REPO_ROOT, benchmark)
    rows = read_rows(root / "discovery_cost.csv")
    cumulative = cumulate(rows)
    svg = chart(cumulative, out_path or root / "discovery_cost.svg") if cumulative else None
    last = cumulative[-1] if cumulative else {}
    cost = float(last.get("cost_usd") or 0.0)
    return {"experiments": len(rows), "cumulative": last, "svg": str(svg) if svg else None,
            "per_dollar": round(last["informative"] / cost, 3) if cumulative and cost > 0 else None, "rows": cumulative}
