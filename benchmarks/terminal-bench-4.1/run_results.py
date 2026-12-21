"""按原生评分和异常日志记录每次评测的结果状态。"""

import json


def collect_result(run):
    """优先读取评分器已经写出的结果，再区分执行和基础设施异常。"""
    trials = sorted(run.glob("native/*/result.json"))
    if not trials:
        return {"status": "no_result", "error_type": "trial_result_missing",
                "error": "缺少 trial result.json"}
    trial = trials[-1].parent
    try:
        result = json.loads((trial / "result.json").read_text())
    except json.JSONDecodeError as error:
        return {"status": "result_invalid", "error_type": "trial_result_invalid_json",
                "error": f"结果 JSON 无效 {error}"}
    summary_path = trial / "agent/acp-summary.json"
    if summary_path.exists():
        summary = json.loads(summary_path.read_text())
        if summary.get("error"):
            return {"status": "agent_failed", "error_type": "agent_summary_error",
                    "error": str(summary["error"])[:2000]}

    reward_json = trial / "verifier/reward.json"
    reward_text = trial / "verifier/reward.txt"
    if reward_json.exists():
        reward = json.loads(reward_json.read_text())["reward"]
    elif reward_text.exists():
        reward = float(reward_text.read_text().strip())
    else:
        exception = result.get("exception_info") or {}
        message = str(exception.get("exception_message", "评分文件缺失"))
        return {"status": "verifier_failed", "error_type": "reward_missing",
                "error": message[-2500:]}

    exception = result.get("exception_info") or {}
    record = {"status": "scored", "reward": reward, "trial_dir": str(trial)}
    if exception:
        # 评分文件已经写出时，异常属于评分结果收集阶段，保留分数并附带诊断。
        record["harness_warning"] = str(exception.get("exception_message", ""))[-2500:]
        record["error_type"] = "post_score_collection_error"
    return record
