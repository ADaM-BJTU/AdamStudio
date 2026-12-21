"""评估 Agent 命令行入口（python3 -B -m env_interface.evalagent <子命令>）。

把命令行参数翻译成对 env_interface.evalagent.round 等模块的调用，本身没有业务逻辑。
成功的调用把结果的 JSON 写到 stdout 并返回 0；出错的调用把 {"error": "<消息>"} 写到 stderr 并返回 2。
这段说明同时是 `--help` 的描述文字（argparse 会把它排成一段），所以子命令一览和运行前提写在紧随其后的注释里。

# 子命令一览：
# seed   --benchmark 评测 --from <种子文件>              把经验种子写进经验库（已有同编号的条目跳过）
# run    --benchmark 评测 --plan <计划> --stage <阶段>   跑一轮：卷宗、诊断、开方、构建、测试、结算
#        [--round 轮次号] [--model 通道键] [--k 3] [--max-rx 2] [--steps …] [--redo …] [--only 对象名 …] [--solver 模型名]
#        [--max-wait-sec 5400] [--lock-wait-sec 3600] [--outage-wait-sec 21600]
#        通道不可用（额度用完、触发频率限制）时，评估 Agent 的调用和被测试次都会等到恢复再继续，不记成失败。
# index  --benchmark 评测 [--task 题号]                  列出试次索引（核对证据的归属与失败项），不调模型
# verify --benchmark 评测 --round 轮次号                 按当前的核对规则重算一轮的诊断可核实率，不调模型
# reset  --benchmark 评测 --round 轮次号 --object 对象名 --prescription 处方名   归档一条处方的产物并清账，之后重跑会重新构建和测试它
# curve  --benchmark 评测 [--out 图.svg]                发现与成本曲线（累计成本 → 累计信息增量、新缺口、新维度），不调模型
# report --benchmark 评测 [--round 轮次号 …]             打印一轮（或几轮合并的阶段）的汇总与两条及格线，不调模型
#
# 运行前提：
# - 先加载模型环境，让通道引用的凭据变量存在：source envscaler/load-model-env.sh；
# - 用评测自己的 Python 环境启动（它带着判分要用的依赖），例：benchmarks/<评测>/.venv/bin/python -B -m env_interface.evalagent …；
# - --model 是 envscaler/shared/llm.yaml 里 models 一节的键名（评估 Agent 用的模型通道），不是模型号。
# 接着跑同一轮：再给同一个 --round 即可，已有产物的步骤不重做。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from . import evidence, round as round_mod
from .knowledge import Knowledge, load_seed


def _seed(args: argparse.Namespace) -> dict[str, Any]:
    """把种子文件里的经验写进经验库；返回 {added, skipped, path}。"""
    book = Knowledge(evidence.knowledge_root(round_mod.REPO_ROOT, args.benchmark))
    known = {e.get("exp_id") for e in book.experience}
    records = load_seed(Path(args.from_seed))
    added = [r for r in records if r["exp_id"] not in known]
    book.experience.extend(added)
    book.save()
    return {"added": len(added), "skipped": len(records) - len(added), "path": str(book.path["experience"]),
            "kinds": sorted({str(r.get("kind")) for r in book.experience})}


def _run(args: argparse.Namespace) -> dict[str, Any]:
    """跑一轮（或接着跑）；返回写给人看的摘要。"""
    from .agent import Runner

    root = evidence.evolution_root(round_mod.REPO_ROOT, args.benchmark)
    round_id = args.round or round_mod.new_round_id()
    work = root / round_id
    model_key = args.model
    if not model_key and (work / "round.json").is_file():
        model_key = json.loads((work / "round.json").read_text(encoding="utf-8")).get("evaluator_channel") or ""
    if not model_key:
        raise ValueError("新开一轮必须给 --model（评估 Agent 用的模型通道，llm.yaml 里的键名）")
    steps = frozenset(s.strip() for s in args.steps.split(",") if s.strip()) if args.steps else frozenset(round_mod.STEPS)
    redo = frozenset(s.strip() for s in args.redo.split(",") if s.strip())
    unknown = (steps | redo) - set(round_mod.STEPS)
    if unknown:
        raise ValueError(f"未知的步骤：{', '.join(sorted(unknown))}；可选：{', '.join(round_mod.STEPS)}")
    runner = Runner(round_mod.REPO_ROOT, model_key, work / "agent", namespace=round_id)
    ctx = round_mod.Context(benchmark=args.benchmark, round_id=round_id, work=work, runner=runner, steps=steps, redo=redo, k=max(1, args.k),
                            max_rx=max(1, args.max_rx), min_new=max(0, args.min_new), repair_rounds=max(0, args.repair_rounds),
                            max_wait_sec=max(60.0, args.max_wait_sec), lock_wait_sec=max(0.0, args.lock_wait_sec),
                            outage_wait_sec=max(0.0, args.outage_wait_sec), solver=args.solver or "")
    targets = round_mod.load_plan(Path(args.plan), args.stage)
    if args.only:
        wanted = set(args.only)
        targets = [t for t in targets if round_mod.object_name(t) in wanted or t["task_id"] in wanted]
    report = round_mod.run_round(ctx, targets)
    return _digest(work / "round.json", report)


def _digest(path: Path | None, report: dict[str, Any]) -> dict[str, Any]:
    """把 round.json（或几轮合并的阶段汇总）压成一份摘要：路径、评估 Agent 的模型与通道、两条及格线、合计、每个对象一行。"""
    objects = []
    for item in report.get("objects", []):
        line = {"round": item.get("round_id"), "object": round_mod.object_name(item), "solver": item.get("solver"), "dossier": item.get("dossier"),
                "diagnosis": {k: (item.get("diagnosis") or {}).get(k) for k in ("gaps", "citation", "rate_ok")},
                "diagnose_error": (item.get("diagnosis") or {}).get("error"), "propose_error": (item.get("proposals") or {}).get("error"),
                "paused": item.get("paused"), "error": item.get("error"), "prescriptions": []}
        for p in item.get("prescriptions", []):
            line["prescriptions"].append({k: p.get(k) for k in ("name", "kind", "layer", "mechanism", "built_ok", "info_type", "verified",
                                                                 "informative", "new_dimension", "behavior_shift", "control", "variant", "delta", "pairs",
                                                                 "drop_rounds", "failed_checks", "rounds", "changed_files", "failed_gates", "error", "warning")
                                          if p.get(k) not in (None, [], {})})
        objects.append(line)
    return {"round_json": str(path) if path else None, "rounds": report.get("rounds"), "round_id": report.get("round_id"),
            "evaluator_model": report.get("evaluator_model"), "evaluator_channel": report.get("evaluator_channel"),
            "thresholds": report.get("thresholds"), "totals": report.get("totals"), "objects": objects}


def _index(args: argparse.Namespace) -> dict[str, Any]:
    """列出试次索引（可按题号过滤），每行带失败项，供人核对证据层；不调模型。"""
    targets = [{"task_id": args.task}] if args.task else [{"task_id": t["task_id"]} for t in round_mod.api.list_tasks(args.benchmark)]
    index = round_mod.build_index(args.benchmark, targets)
    rows = index.for_task(args.task) if args.task else index.rows
    out = []
    for row in rows[-args.limit:]:
        pack = evidence.pack(row)
        out.append({"trial": row["trial"], "rel": row["rel"], "task_id": row["task_id"], "branch_id": row["branch_id"], "date": pack["date"][:10],
                    "model": pack["model"]["name"], "reward": pack["outcome"]["reward"], "termination": pack["outcome"]["termination"],
                    "noise": pack["noise"], "failed": evidence.failed_checks(pack)})
    return {"rows": len(rows), "shown": len(out), "trials": out}


def _verify(args: argparse.Namespace) -> dict[str, Any]:
    """不调模型：按当前的引用核对规则重算一轮里各对象的诊断可核实率。"""
    work = evidence.evolution_root(round_mod.REPO_ROOT, args.benchmark) / args.round
    if not (work / "round.json").is_file():
        raise ValueError(f"这一轮还没有报告：{work / 'round.json'}")
    ctx = round_mod.Context(benchmark=args.benchmark, round_id=args.round, work=work, runner=None)
    return round_mod.reverify(ctx)


def _reset(args: argparse.Namespace) -> dict[str, Any]:
    """把一条处方的产物归档并清账，之后重跑会重新构建和测试它（--keep-artifacts 时沿用构建与试次，只重新结算）。"""
    work = evidence.evolution_root(round_mod.REPO_ROOT, args.benchmark) / args.round
    if not (work / "round.json").is_file():
        raise ValueError(f"这一轮还没有报告：{work / 'round.json'}")
    ctx = round_mod.Context(benchmark=args.benchmark, round_id=args.round, work=work, runner=None)
    return round_mod.reset_prescription(ctx, args.object, args.prescription, keep_artifacts=args.keep_artifacts)


def _curve(args: argparse.Namespace) -> dict[str, Any]:
    """把发现表画成发现与成本曲线（累计成本 → 累计发现），返回累计表和图的路径。"""
    from . import curve

    return curve.summarize(args.benchmark, Path(args.out) if args.out else None)


def _report(args: argparse.Namespace) -> dict[str, Any]:
    """读一轮或几轮的 round.json 并打印汇总；不给 --round 时取最新的一轮，给多个 --round 时合并成阶段汇总。"""
    root = evidence.evolution_root(round_mod.REPO_ROOT, args.benchmark)
    paths = [root / r / "round.json" for r in (args.round or [])]
    if not paths:
        candidates = sorted(root.glob("ev-*/round.json"))
        paths = candidates[-1:]
    missing = [str(p) for p in paths if not p.is_file()]
    if missing:
        raise ValueError("没有找到轮次报告：" + "、".join(missing) + "；先跑 run，或用 --round 指定轮次号")
    if len(paths) == 1:
        return _digest(paths[0], json.loads(paths[0].read_text(encoding="utf-8")))
    return _digest(None, round_mod.stage_report(paths))


def main(argv: list[str] | None = None) -> int:
    """命令行入口：成功返回 0 并把结果 JSON 写到 stdout；出错返回 2 并把 {"error": …} 写到 stderr。"""
    parser = argparse.ArgumentParser(prog="python3 -B -m env_interface.evalagent", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("seed", help="把经验种子写进经验库")
    p.add_argument("--benchmark", required=True, help="已注册评测标识")
    p.add_argument("--from", dest="from_seed", required=True, help="种子文件（YAML 列表）")
    p.set_defaults(func=_seed)

    p = sub.add_parser("run", help="跑一轮：卷宗、诊断、开方、构建、测试、结算")
    p.add_argument("--benchmark", required=True, help="已注册评测标识")
    p.add_argument("--plan", required=True, help="试点计划文件（YAML，stages 下按阶段列出对象）")
    p.add_argument("--stage", required=True, help="计划里的阶段名，例：base 或 branch")
    p.add_argument("--round", help="轮次号；给了就接着跑这一轮")
    p.add_argument("--model", help="评估 Agent 用的模型通道（llm.yaml 的 models 键名）；接着跑时不给沿用原通道")
    p.add_argument("--k", type=int, default=3, help="对照臂与难臂各跑几轮（默认 3）")
    p.add_argument("--max-rx", type=int, default=2, help="每个对象最多几条处方（默认 2）")
    p.add_argument("--min-new", type=int, default=1, help="每个对象至少几条是新取值或新维度（默认 1）")
    p.add_argument("--repair-rounds", type=int, default=2, help="构建不过门禁时最多修补几轮（默认 2）")
    p.add_argument("--steps", help="只做这几步（逗号分隔）：dossier,diagnose,propose,build,test,review；不给就全做")
    p.add_argument("--redo", default="", help="重做这几步（逗号分隔）；build 含重新测试")
    p.add_argument("--only", action="append", default=[], help="只处理这些对象（题号或分支号，可重复）")
    p.add_argument("--solver", help="被测模型名；不给时取这道题最近一次试次记录的模型")
    p.add_argument("--max-wait-sec", type=float, default=5400, help="单个试次最长等待秒数（默认 5400）")
    p.add_argument("--lock-wait-sec", type=float, default=3600, help="分集锁被占时最多等多久（默认 3600）")
    p.add_argument("--outage-wait-sec", type=float, default=21600, help="模型通道不可用（额度、频率限制）时最多等多久再放弃（默认 21600）")
    p.set_defaults(func=_run)

    p = sub.add_parser("index", help="列出试次索引（核对证据归属与失败项）")
    p.add_argument("--benchmark", required=True, help="已注册评测标识")
    p.add_argument("--task", help="只看这道题")
    p.add_argument("--limit", type=int, default=40, help="最多列出几个试次（取最近的）")
    p.set_defaults(func=_index)

    p = sub.add_parser("verify", help="不调模型：按当前核对规则重算一轮的诊断可核实率")
    p.add_argument("--benchmark", required=True, help="已注册评测标识")
    p.add_argument("--round", required=True, help="轮次号")
    p.set_defaults(func=_verify)

    p = sub.add_parser("reset", help="把一条处方的产物归档并清账（驱动程序出错、需要重跑这条处方时用）")
    p.add_argument("--benchmark", required=True, help="已注册评测标识")
    p.add_argument("--round", required=True, help="轮次号")
    p.add_argument("--object", required=True, help="对象名：原题的题号或分支号")
    p.add_argument("--prescription", required=True, help="处方的 name")
    p.add_argument("--keep-artifacts", action="store_true", help="保留处方目录（构建结果与试次），只清结算：重跑时只重新结算")
    p.set_defaults(func=_reset)

    p = sub.add_parser("curve", help="发现与成本曲线：累计试次成本对应累计信息增量、新缺口、新维度")
    p.add_argument("--benchmark", required=True, help="已注册评测标识")
    p.add_argument("--out", help="SVG 的输出路径；不给时写到 output/evolution/discovery_cost.svg")
    p.set_defaults(func=_curve)

    p = sub.add_parser("report", help="打印一轮（或几轮合并的阶段）的汇总与两条及格线")
    p.add_argument("--benchmark", required=True, help="已注册评测标识")
    p.add_argument("--round", action="append", help="轮次号（可重复：给几轮就合并成阶段汇总）；不给时取最新一轮")
    p.set_defaults(func=_report)

    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
