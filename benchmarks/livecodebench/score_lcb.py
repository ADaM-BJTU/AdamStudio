#!/usr/bin/env python3
"""Call the official LCB metric on the exact prepared question set, offline."""
import argparse
import json
import sys
from pathlib import Path


def align(problems, outputs):
    # 官方整套 CLI 按题序配对，这里先检查固定题集或指定子集的 ID 完全一致。
    wanted = [str(row["question_id"]) for row in problems]
    got = [str(row["question_id"]) for row in outputs]
    if len(wanted) != len(set(wanted)) or len(got) != len(set(got)):
        raise ValueError("Duplicate question_id")
    if set(wanted) != set(got):
        raise ValueError(f"Question ID mismatch: missing={sorted(set(wanted)-set(got))}, extra={sorted(set(got)-set(wanted))}")
    indexed = {str(row["question_id"]): row["code_list"] for row in outputs}
    ordered = sorted(problems,key=lambda row:str(row["question_id"]))
    code = [indexed[str(row["question_id"])] for row in ordered]
    if any(len(row)!=1 or not isinstance(row[0],str) for row in code):
        raise ValueError("Baseline scoring requires exactly one code string per question")
    return ordered, code


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--problems",type=Path,required=True)
    parser.add_argument("--outputs",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--task-ids",type=Path,help="Optional JSON list of question IDs for a recorded subset")
    parser.add_argument("--timeout",type=int,default=6)
    parser.add_argument("--workers",type=int,default=1)
    args=parser.parse_args()
    benchmark = Path(__file__).resolve().parent
    sys.path.insert(0, str(benchmark / "upstream"))
    problems=json.loads(args.problems.read_text())
    if args.task_ids:
        ids=set(map(str,json.loads(args.task_ids.read_text())))
        problems=[row for row in problems if str(row["question_id"]) in ids]
        if {str(row["question_id"]) for row in problems} != ids:
            raise ValueError("Subset includes unknown question IDs")
    rows,codes=align(problems,json.loads(args.outputs.read_text()))
    from lcb_runner.benchmarks.code_generation import CodeGenerationProblem
    from lcb_runner.evaluation import codegen_metrics
    from lcb_runner.evaluation import extract_instance_results
    # 用官方数据类构建隐藏测试输入，执行与 custom_evaluator 相同的 codegen metric。
    samples=[CodeGenerationProblem(**row).get_evaluation_sample() for row in rows]
    metrics=codegen_metrics(samples,codes,num_process_evaluate=args.workers,timeout=args.timeout)
    report={"protocol":"native_lcb_codegen_metrics", "question_ids":[str(r["question_id"]) for r in rows],
            "question_count":len(rows),"metrics":metrics[0],"graded":extract_instance_results(metrics[1])}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps({"question_count":len(rows),"metrics":metrics[0]}))


if __name__ == "__main__":
    main()

