"""Collect Harbor submissions by task ID; missing or repeated results stay visible."""
import json
from pathlib import Path
from .core import read_json, write_json


def collect_trials(run):
    found = {}
    for result_path in Path(run).rglob("result.json"):
        result = read_json(result_path)
        raw_name = result.get("task_name")
        if not raw_name:  # A job summary is not a task result.
            continue
        # Harbor records org/name from task.toml; manifests use the directory ID.
        name = raw_name.rsplit("/", 1)[-1]
        if name in found:
            raise ValueError(f"Multiple trials for {name}; select one attempt explicitly")
        error = result.get("exception_info") or result.get("error") or result.get("verifier_error")
        found[name] = {"root": result_path.parent, "error": error, "result": result}
    return found


def export_run(suite, name, run, selected=None):
    # 以题单为准收集提交，生成失败也在导出中保留同一题号。
    manifest = read_json(suite.task_root(name)/"manifest.json")
    records = manifest["tasks"]
    if selected:
        records = [row for row in records if row["task_id"] in selected]
    trials = collect_trials(run)
    expected = {r["task_id"] for r in records}
    if extras := set(trials)-expected:
        raise ValueError(f"Unexpected trial IDs: {sorted(extras)}")
    outputs, statuses = [], []
    for record in records:
        task_id = record["task_id"]
        trial = trials.get(task_id)
        submission = trial["root"]/"artifacts/submission" if trial else None
        state = "missing_trial" if not trial else "execution_error" if trial["error"] else "generated"
        if name == "livecodebench":
            code = submission/"solution.py" if submission else None
            if code and code.is_file() and not trial["error"]:
                solution = code.read_text(encoding="utf-8")
            else:
                solution = ""
                if state == "generated":
                    state = "missing_artifact"
            # Preserve every expected ID. Empty code records failed generation;
            # the native evaluator will score it as failure, not omit the denominator.
            outputs.append({"question_id": record["source_id"], "code_list": [solution]})
        else:
            files = sorted(str(p.relative_to(submission)) for p in submission.rglob("*") if p.is_file()) if submission and submission.is_dir() else []
            if not files and state == "generated":
                state = "missing_artifact"
            outputs.append({"task_id": record["source_id"], "deliverable_dir": str(submission) if submission else None,
                            "files": files, "grading_status": "pending_external_grading", "score": None})
        statuses.append({"task_id": task_id, "status": state})
    target = Path(run)/"exports"
    write_json(target/"submissions.json", outputs)
    write_json(target/"coverage.json", {"expected": len(records), "tasks": statuses,
               "generated": sum(r["status"] == "generated" for r in statuses)})
    return target/"submissions.json"


def summarize(run):
    if (Path(run) / "generate-config.json").is_file() and (Path(run) / "plan.json").is_file():
        plan = read_json(Path(run) / "plan.json")
        if plan["benchmark"] == "swe-bench-pro-v2":
            from .swepro import summarize_replay
            return summarize_replay(plan["selected_task_ids"], collect_trials(Path(run) / "generate"),
                                    collect_trials(Path(run) / "native"))
    trials = collect_trials(run)
    rows = []
    for name, item in sorted(trials.items()):
        result = item["result"]
        rewards = (result.get("verifier_result") or {}).get("rewards", result.get("rewards"))
        rows.append({"task_id": name, "state": "execution_error" if item["error"] else "graded" if rewards is not None else "ungraded",
                     "rewards": rewards, "path": str(item["root"])})
    return {"trial_count": len(rows), "graded": sum(r["state"] == "graded" for r in rows), "trials": rows}
