#!/usr/bin/env python3
"""Join external GDPval grades to submissions, retaining missing grades as pending."""
import argparse
import json
from pathlib import Path


def merge(submissions, grades, protocol):
    # 用提交的原始题号回填外部成绩，每个交付物都保留对应的评分状态。
    wanted={row["task_id"] for row in submissions}
    ids=[row["task_id"] for row in grades]
    if len(ids)!=len(set(ids)) or set(ids)-wanted:
        raise ValueError("Duplicate or unexpected GDPval grade task IDs")
    if not protocol.strip(): raise ValueError("Name the grading protocol")
    mapped={row["task_id"]: row for row in grades}
    rows=[]
    for task in submissions:
        grade=mapped.get(task["task_id"])
        if grade is not None and grade.get("score") is None:
            raise ValueError("A completed grade must carry its native score")
        rows.append({"task_id":task["task_id"],"status":"graded" if grade else "pending_external_grading",
                     "grade":grade})
    return {"protocol":protocol,"expected":len(rows),"graded":len(grades),"tasks":rows}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submissions",type=Path,required=True)
    parser.add_argument("--grades",type=Path,required=True)
    parser.add_argument("--protocol",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    result=merge(json.loads(args.submissions.read_text()),json.loads(args.grades.read_text()),args.protocol)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
