"""结算：一次测试跑完后判断它带来了什么信息，把结论写进三本账，并记一行"发现与成本"。

信息增量有两类来源：得分的变化，和行为的变化（步数、工具使用、改文件、跑测试、联网等）。

得分这一类按测试结果判定（info_type），k 是两臂都有效的配对轮数，d 是难臂低于对照臂的配对轮数：

    结果                                              info_type          账本动作
    ────────────────────────────────────────────────────────────────────────────────────────────────────────
    构建没过门禁                                       gate_rejected      假设记为 inconclusive，经验库记一次"没建成"
    k 不足 2，或有一臂成绩缺失                         inconclusive       假设记为 inconclusive
    k ≥ 2、d ≥ 2，且至少两轮掉在同一类检查项上          new_gap            新增缺口（verified），假设 confirmed
      同上，但失败特征与已知缺口有交集                 confirm_gap        给已知缺口追加一次佐证，假设 confirmed
    k ≥ 2、d ≥ 2，但各轮掉的检查项互不相干             suspected_gap      新增缺口（suspected），假设 confirmed
    只有 1 个有效配对且难臂更低                        suspected_gap      新增缺口（suspected），假设 inconclusive
    处方的方向是 raise，k ≥ 2，难臂高于对照臂 ≥ 2 轮    grader_fix_confirmed  新增一条评分误判（verified），假设 confirmed
    没有稳定变化，处方原本预期会掉（p_hit ≥ 0.5）       falsified          假设 falsified
    没有稳定变化，处方原本也没指望掉                   no_info            假设 inconclusive

行为这一类（behavior_shift）独立于得分来判，见 behavior_shift：比较两臂有效试次的步数、工具调用、改文件次数、各类动作的次数，
取值范围不重叠且相差足够大的特征记为"稳定不同"（例：对照臂三次都跑了测试，难臂三次都没跑）。
得分上是 no_info 而行为有稳定差异时，info_type 改记 behavior_shift，并在缺口账本里记一条类别为 behavior_shift 的观察；
其余情况下行为差异照样写进结算结果。
所以"有信息增量"（informative）= 得分上得出了结论，或者行为上有稳定差异。

处方的方向（direction）大多数是 drop：难臂应当比对照臂低。raise 用在修正评分误判的处方上：
难臂和对照臂公开输入相同，只有难臂的判分改对了，所以预期难臂反而更高。

另外记一个标记 new_dimension：处方是新取值或新维度，并且过了全部门禁。
验收里的正例与反例已经证明这个维度的判分能区分对错解，所以不论被测模型掉不掉分，这都是一条可用的新维度。

"有效掉分"沿用团队的定义：零噪声、低于同期同模型的对照臂；单次掉分只记 suspected，配对复核成立才记 verified。

产物：结算结果写成 <处方目录>/settle.json；全部处方各追加一行到 output/evolution/discovery_cost.csv，
每行是一次实验的信息类型、两臂均分、差值、试次数、用时与成本，发现与成本曲线从这里画。

上游是 round.py；下游是 knowledge.py（三本账）和 testrun.py 的试次行。
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from tools.records import new_id, write_json
from . import evidence
from .knowledge import Knowledge
from .prescriptions import Prescription
from .testrun import clean_scores

INFO_TYPES = ("new_gap", "confirm_gap", "suspected_gap", "grader_fix_confirmed", "behavior_shift", "falsified", "no_info", "inconclusive",
              "gate_rejected")
# 得分上得出了结论的信息类型。
CONCLUSIVE = frozenset({"new_gap", "confirm_gap", "grader_fix_confirmed", "behavior_shift"})
# 立项要求的配对轮数与掉分轮数：3 组配对里至少 2 组掉在同一类错误上。
MIN_PAIRS = 2
MIN_DROP_ROUNDS = 2
# 两臂行为比较：每臂至少几个有效试次；相差多大算"稳定不同"。
MIN_BEHAVIOR_TRIALS = 2
SHIFT_REL = 0.3
SHIFT_ABS = 2.0
# "做没做某类动作"：一臂至少这么高的比例做了、另一臂至多这么低的比例做了，才算有无变了。
FLAG_ON, FLAG_OFF = 2 / 3, 1 / 3
# 按"做没做"判定的动作。
FLAG_ACTIONS = ("test_run", "network")
CSV_COLUMNS = ("round_id", "task_id", "prescription", "kind", "layer", "mechanism", "info_type", "informative", "new_dimension",
               "control_mean", "variant_mean", "delta", "pairs", "trials", "noisy", "minutes", "cost_usd", "behavior_shifts",
               "evaluator_tokens", "evaluator_minutes", "branch_id", "control_branch_id")


def _mean(values: list[float]) -> float | None:
    """平均值；没有数值时返回 None。"""
    return round(sum(values) / len(values), 4) if values else None


def _failing_variant(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """难臂里成绩有效且没拿满分的试次行。"""
    return [r for r in rows if r.get("role") == "variant" and r.get("clean") and r.get("reward") is not None and r["reward"] < 1.0]


def signature(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """难臂的失败特征：在至少两个失败试次里都出现的检查项；返回 {failed_checks, reproducible, terminations}。

    例：三个难臂试次分别掉在 {'a', 'b'}、{'a'}、{'c'} 上，返回 {'failed_checks': ['a'], 'reproducible': True, …}；
        只有一个失败试次时取它的全部失败项，reproducible 是 False；
        判分不带具名检查项时退而看终止原因是否相同。
    """
    failing = _failing_variant(rows)
    seen: dict[str, int] = {}
    for row in failing:
        for check in set(row.get("failed_checks") or []):
            seen[check] = seen.get(check, 0) + 1
    repeated = sorted(c for c, n in seen.items() if n >= 2)
    terminations = sorted({str(r.get("termination")) for r in failing})
    if repeated:
        reproducible = True
    elif not seen:
        # 没有具名检查项（例如只给总分）：终止原因相同就算同一类。
        reproducible = len(failing) >= 2 and len(terminations) == 1
    else:
        reproducible = False
    return {"failed_checks": repeated or sorted(seen), "reproducible": reproducible, "terminations": terminations,
            "failing_trials": [r.get("trial") for r in failing]}


def fixed_checks(rows: list[dict[str, Any]]) -> list[str]:
    """对照臂没通过、而同一轮的难臂通过了的检查项里，至少出现两次的那些（评分修正后被纠正的项）。

    例：对照臂两轮都掉在 {'c29', 'c17'}，难臂对应两轮只掉 {'c17'}，返回 ['c29']。
    """
    control = {r["round"]: set(r.get("failed_checks") or []) for r in rows if r.get("role") == "control" and r.get("clean")}
    variant = {r["round"]: set(r.get("failed_checks") or []) for r in rows if r.get("role") == "variant" and r.get("clean")}
    seen: dict[str, int] = {}
    for i in set(control) & set(variant):
        for check in control[i] - variant[i]:
            seen[check] = seen.get(check, 0) + 1
    return sorted(c for c, n in seen.items() if n >= 2)


def _median(values: list[float]) -> float:
    """中位数。例：_median([2, 9, 4]) 得 4.0。"""
    ordered = sorted(values)
    middle = len(ordered) // 2
    return float(ordered[middle]) if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def behavior_shift(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """比较两臂的行为，返回稳定不同的特征，每项是 {feature, control, variant, change}。

    "稳定不同"不假设分布，只看两件事：两臂的取值范围不重叠（对照臂每一次都多于难臂，或都少于），并且相差足够大
    （中位数相差三成以上，且至少 2 次；一边是 0 另一边至少 2 次也算）。
    "做没做某类动作"（跑没跑测试、联没联网）另按比例判：一臂至少三分之二做了、另一臂至多三分之一做了。
    每臂不足 MIN_BEHAVIOR_TRIALS 个有效试次时不比较，返回空列表。
    例：对照臂三次跑了 3、4、2 次测试，难臂三次一次都没跑，返回
        [{'feature': 'test_run', 'control': [3, 4, 2], 'variant': [0, 0, 0], 'change': -1.0}, {'feature': 'did_test_run', …}]。
    """
    arms = {role: [evidence.features(r.get("behavior") or {}) for r in rows if r.get("role") == role and r.get("clean") and r.get("behavior")]
            for role in ("control", "variant")}
    if min(len(arms["control"]), len(arms["variant"])) < MIN_BEHAVIOR_TRIALS:
        return []
    out: list[dict[str, Any]] = []
    for name in sorted({n for feats in arms["control"] + arms["variant"] for n in feats}):
        control = [float(f.get(name, 0)) for f in arms["control"]]
        variant = [float(f.get(name, 0)) for f in arms["variant"]]
        center_c, center_v = _median(control), _median(variant)
        gap = abs(center_v - center_c)
        separated = max(variant) < min(control) or min(variant) > max(control)
        if separated and gap >= SHIFT_ABS and gap >= SHIFT_REL * max(center_c, center_v):
            out.append({"feature": name, "control": [int(x) for x in control], "variant": [int(x) for x in variant],
                        "change": round((center_v - center_c) / center_c, 3) if center_c else None})
    for action in FLAG_ACTIONS:
        control = [1 if f.get(action, 0) else 0 for f in arms["control"]]
        variant = [1 if f.get(action, 0) else 0 for f in arms["variant"]]
        rate_c, rate_v = sum(control) / len(control), sum(variant) / len(variant)
        if (rate_c >= FLAG_ON and rate_v <= FLAG_OFF) or (rate_v >= FLAG_ON and rate_c <= FLAG_OFF):
            out.append({"feature": f"did_{action}", "control": control, "variant": variant, "change": round(rate_v - rate_c, 3)})
    return out


def judge(rows: list[dict[str, Any]], rx: Prescription, built: dict[str, Any], book: Knowledge, model: str,
          review: dict[str, Any] | None = None) -> dict[str, Any]:
    """只做判定，不改账本：返回结算结果（info_type、两臂成绩、差值、失败特征、行为差异、是否命中已知缺口、成本）。

    review 是行为复核的结果（round._review_behavior 的产出）：评估 Agent 读两臂轨迹后报告的行为差异，引文已核对；只用核实了的那些。
    """
    control, variant = clean_scores(rows, "control"), clean_scores(rows, "variant")
    paired = sorted(set(control) & set(variant))
    drops = [i for i in paired if variant[i] < control[i]]
    raises = [i for i in paired if variant[i] > control[i]]
    built_ok = bool(built.get("ok"))
    sign = signature(rows) if built_ok else {"failed_checks": [], "reproducible": False, "terminations": [], "failing_trials": []}
    shift = behavior_shift(rows) if built_ok else []
    reviewed = [s for s in (review or {}).get("shifts") or [] if s.get("verified")]
    c_mean, v_mean = _mean([control[i] for i in paired]), _mean([variant[i] for i in paired])
    delta = round(v_mean - c_mean, 4) if c_mean is not None and v_mean is not None else None
    new_dimension = built_ok and rx.kind in ("new_option", "new_dimension")
    known = book.find_gap(rx.task_id, model, set(sign["failed_checks"])) if sign["failed_checks"] else None

    if not built_ok:
        info, verified = "gate_rejected", False
    elif len(paired) < MIN_PAIRS:
        info = "suspected_gap" if len(paired) == 1 and len(drops) == 1 else "inconclusive"
        verified = False
    elif len(drops) >= MIN_DROP_ROUNDS and (delta or 0) < 0:
        verified = True
        if not sign["reproducible"]:
            info = "suspected_gap"
        else:
            info = "confirm_gap" if known else "new_gap"
    elif rx.direction == "raise" and len(raises) >= MIN_DROP_ROUNDS and (delta or 0) > 0:
        verified, info = True, "grader_fix_confirmed"
    else:
        verified = False
        info = "falsified" if rx.p_hit >= 0.5 else "no_info"
    # 得分上没有结论、但行为有稳定差异（量出来的，或行为复核核实了的）：这次实验的信息增量在行为上。
    if info == "no_info" and (shift or reviewed):
        info = "behavior_shift"

    costs = [r["cost_usd"] for r in rows if isinstance(r.get("cost_usd"), (int, float))]
    return {
        "info_type": info, "verified": verified, "informative": info in CONCLUSIVE or bool(shift) or bool(reviewed),
        "new_dimension": new_dimension, "known_gap_id": (known or {}).get("gap_id"),
        "direction": rx.direction,
        "control": {"scores": [control[i] for i in paired], "mean": c_mean},
        "variant": {"scores": [variant[i] for i in paired], "mean": v_mean},
        "delta": delta, "pairs": len(paired), "drop_rounds": len(drops), "raise_rounds": len(raises), "signature": sign,
        "fixed_checks": fixed_checks(rows) if info == "grader_fix_confirmed" else [],
        "behavior_shift": shift,
        "behavior_review": reviewed, "behavior_review_error": (review or {}).get("error"),
        "cost": {"trials": len(rows), "noisy": sum(1 for r in rows if not r.get("clean")),
                 "minutes": round(sum(r.get("duration_min") or 0 for r in rows), 1),
                 "cost_usd": round(sum(costs), 4) if costs else None, "priced_trials": len(costs)},
    }


def apply(result: dict[str, Any], rows: list[dict[str, Any]], rx: Prescription, built: dict[str, Any], book: Knowledge, *,
          round_id: str, hyp_id: str, model: str, reason: str = "") -> dict[str, Any]:
    """把 judge() 的结果写进三本账（就地修改 book，不落盘）；返回新增或更新的缺口记录（没有时是 None）。

    reason 是门禁拒绝时的报错摘要，写进经验库和假设账本。
    """
    info = result["info_type"]
    sign, verified = result["signature"], result["verified"]
    failing = [{"trial": r.get("trial"), "checks": r.get("failed_checks") or [], "reward": r.get("reward")}
                for r in _failing_variant(rows)][:6]

    # 1. 假设账本。
    status = {"new_gap": "confirmed", "confirm_gap": "confirmed", "suspected_gap": "confirmed" if verified else "inconclusive",
              "grader_fix_confirmed": "confirmed", "behavior_shift": "inconclusive", "falsified": "falsified", "no_info": "inconclusive",
              "inconclusive": "inconclusive", "gate_rejected": "inconclusive"}[info]
    note = reason if info == "gate_rejected" else (
        f"对照均分 {result['control']['mean']}，难臂均分 {result['variant']['mean']}，差值 {result['delta']}；"
        f"掉分特征：{'、'.join(sign['failed_checks'])[:400] or '无'}")
    if result.get("behavior_shift") or result.get("behavior_review"):
        note += "；行为差异：" + "；".join([_shift_text(result["behavior_shift"])] + [s["summary"] for s in result["behavior_review"]])[:600]

    # 2. 缺口账本。
    gap = None
    if info == "grader_fix_confirmed":
        control_rows = [r for r in rows if r.get("role") == "control" and r.get("clean") and r.get("reward") is not None and r["reward"] < 1.0]
        gap = book.add_gap({
            "task_id": rx.task_id, "branch_id": built.get("control_branch_id") or built.get("branch_id"), "parent_branch_id": rx.parent_branch_id,
            "model": model, "category": "grader_misjudgment", "summary": "评分误判（配对实验验证）：" + rx.expected.effect[:300], "layer": rx.layer,
            "mechanism": rx.mechanism, "failure_signature": {"misjudged_checks": result.get("fixed_checks") or sign["failed_checks"]},
            "evidence": [{"trial": r.get("trial"), "checks": r.get("failed_checks") or [], "reward": r.get("reward")} for r in control_rows][:6],
            "status": "verified", "hypothesis": hyp_id, "round": round_id,
        })
        result["gap_id"] = gap["gap_id"]
        note = (f"对照均分 {result['control']['mean']}，难臂（判分修正后）均分 {result['variant']['mean']}，差值 {result['delta']}；"
                f"被纠正的检查项：{'、'.join(result.get('fixed_checks') or [])[:400] or '无具名项'}")
    elif info in ("new_gap", "confirm_gap", "suspected_gap") and sign["failed_checks"]:
        if info == "confirm_gap" and result.get("known_gap_id"):
            gap = next((g for g in book.gaps if g.get("gap_id") == result["known_gap_id"]), None)
            if gap:
                gap.setdefault("confirmations", []).append({"round": round_id, "branch_id": built.get("branch_id"),
                                                            "control_mean": result["control"]["mean"], "variant_mean": result["variant"]["mean"],
                                                            "evidence": failing})
        else:
            gap = book.add_gap({
                "task_id": rx.task_id, "branch_id": built.get("branch_id"), "parent_branch_id": rx.parent_branch_id, "model": model,
                "category": "behavior_gap", "summary": rx.expected.effect[:400], "layer": rx.layer, "mechanism": rx.mechanism,
                "failure_signature": {"failed_checks": sign["failed_checks"], "terminations": sign["terminations"]},
                "evidence": failing, "status": "verified" if verified and sign["reproducible"] else "suspected",
                "hypothesis": hyp_id, "round": round_id,
            })
            result["gap_id"] = gap["gap_id"]
    book.close_hypothesis(hyp_id, status, note)

    # 2b. 行为观察：两臂行为有稳定差异时，在缺口账本里记一条类别为 behavior_shift 的观察（它不是缺口，但下一轮诊断要知道）。
    measured, reviewed = result.get("behavior_shift") or [], result.get("behavior_review") or []
    if measured or reviewed:
        clean = [r for r in rows if r.get("clean") and r.get("trial")]
        observed = book.add_gap({
            "task_id": rx.task_id, "branch_id": built.get("branch_id"), "parent_branch_id": rx.parent_branch_id, "model": model,
            "category": "behavior_shift", "status": "observed",
            "summary": "行为变化：" + "；".join([_shift_text(measured)[:400]] + [s["summary"][:200] for s in reviewed])[:600],
            "layer": rx.layer, "mechanism": rx.mechanism,
            "behavior_signature": {"measured": measured,
                                   "reviewed": [{k: s.get(k) for k in ("feature", "summary", "control_trials", "variant_trials", "quotes")} for s in reviewed]},
            "evidence": [{"role": r.get("role"), "trial": r.get("trial"), "reward": r.get("reward"),
                          "features": evidence.features(r.get("behavior") or {})} for r in clean][:8],
            "hypothesis": hyp_id, "round": round_id,
        })
        result["behavior_gap_id"] = observed["gap_id"]

    # 3. 经验库：这条处方用的加强机制记一次实验结果；经验库里还没有这种机制时先立一条。
    entry = _mechanism_entry(book, rx.mechanism)
    if entry is None:
        entry = {"exp_id": new_id("exp"), "kind": "mechanism", "mechanism": rx.mechanism, "layers": [rx.layer],
                 "summary": "评估 Agent 提出并检验的机制：" + rx.rationale[:200], "source": "evalagent", "round": round_id}
        book.experience.append(entry)
    result["mechanism_entry"] = {"exp_id": entry["exp_id"], "mechanism": entry.get("mechanism")}
    book.record_outcome({"exp_id": entry["exp_id"], "verified": verified, "delta": result["delta"], "built": bool(built.get("ok")),
                         "info_type": info, "informative": bool(result.get("informative")), "behavior_shifts": len(result.get("behavior_shift") or []),
                         "kind": rx.kind, "round": round_id, "prescription": rx.name, "task_id": rx.task_id,
                         "branch_id": built.get("branch_id"), "reason": reason[:400]})
    result["exp_id"] = entry["exp_id"]
    return gap


def _shift_text(shift: list[dict[str, Any]]) -> str:
    """把行为差异写成一句话：特征名、对照臂的取值、难臂的取值。

    例：_shift_text([{'feature': 'test_run', 'control': [3, 4, 2], 'variant': [0, 0, 0]}]) 得 'test_run 对照 [3, 4, 2] → 难臂 [0, 0, 0]'。
    """
    return "；".join(f"{s['feature']} 对照 {s['control']} → 难臂 {s['variant']}" for s in shift)


def _mechanism_entry(book: Knowledge, mechanism: str) -> dict[str, Any] | None:
    """找出一条处方对应的经验条目；经验库里没有这种机制时返回 None。

    处方里写的机制名常带着种子编号和说明，例：'X0010 boundary_samples（验证器隐藏边界样例钉死口径，配对照臂）'。
    先按原样找；找不到时，经验条目的种子编号或机制名出现在处方写的字符串里，就算同一种机制（例：对回 X0010 的 boundary_samples）。
    这样多次实验的结果会累加到同一条经验上，而不是每次新立一条。
    """
    text = (mechanism or "").strip().lower()
    if not text:
        return None
    known = [e for e in book.experience if e.get("mechanism")]
    exact = next((e for e in known if str(e["mechanism"]).strip().lower() == text), None)
    if exact:
        return exact
    for item in known:
        if str(item.get("exp_id") or "").lower() in text or str(item["mechanism"]).strip().lower() in text:
            return item
    return None


def write_row(csv_path: Path, result: dict[str, Any], rx: Prescription, built: dict[str, Any], *, round_id: str,
              evaluator: dict[str, Any] | None = None) -> None:
    """往发现与成本表追加一行；文件不存在时先写表头。evaluator 是评估 Agent 在这条处方上的 token 与用时。"""
    evaluator = evaluator or {}
    cost = result["cost"]
    row = {
        "round_id": round_id, "task_id": rx.task_id, "prescription": rx.name, "kind": rx.kind, "layer": rx.layer,
        "mechanism": rx.mechanism, "info_type": result["info_type"], "informative": int(bool(result.get("informative"))),
        "new_dimension": int(result["new_dimension"]),
        "control_mean": result["control"]["mean"], "variant_mean": result["variant"]["mean"], "delta": result["delta"],
        "pairs": result["pairs"], "trials": cost["trials"], "noisy": cost["noisy"], "minutes": cost["minutes"],
        "cost_usd": cost["cost_usd"], "behavior_shifts": len(result.get("behavior_shift") or []),
        "evaluator_tokens": evaluator.get("tokens"), "evaluator_minutes": evaluator.get("minutes"),
        "branch_id": built.get("branch_id"), "control_branch_id": built.get("control_branch_id"),
    }
    exists = Path(csv_path).is_file()
    if exists:
        _align_header(csv_path)
    with Path(csv_path).open("a", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
        if not exists:
            writer.writeheader()
        writer.writerow(row)


def _align_header(csv_path: Path) -> None:
    """发现表的表头是旧版本时（少了后来加的列），把旧表头和旧行改成新的列：缺的列补空值。"""
    with Path(csv_path).open(encoding="utf-8", newline="") as src:
        reader = csv.DictReader(src)
        names = reader.fieldnames or []
        rows = list(reader)
    if tuple(names) == CSV_COLUMNS:
        return
    with Path(csv_path).open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for old in rows:
            writer.writerow({k: v for k, v in old.items() if k in CSV_COLUMNS})


def save(result: dict[str, Any], rx_dir: Path) -> None:
    """把结算结果写到处方目录的 settle.json。"""
    write_json(Path(rx_dir) / "settle.json", result)
