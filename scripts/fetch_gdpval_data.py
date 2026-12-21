#!/usr/bin/env python3
"""Fetch official Gold data and separate agent references from expert grading files."""
import json
from pathlib import Path, PurePosixPath


def main():
    from huggingface_hub import snapshot_download
    import pyarrow.parquet as pq
    import shutil
    root=Path(__file__).resolve().parents[1]
    source=json.loads((root/"configs/sources.lock.json").read_text())["gdpval"]
    snapshot=Path(snapshot_download(repo_id=source["dataset"],repo_type="dataset",revision=source["dataset_revision"],
                                   cache_dir=root/"cache/huggingface"))
    files=list((snapshot/"data").glob("*.parquet"))
    rows=[row for file in files for row in pq.read_table(file).to_pylist()]
    if len(rows)!=220 or len({r["task_id"] for r in rows})!=220: raise ValueError("Expected 220 Gold tasks")
    dest=root/"benchmarks/gdpval/datasets/raw"
    dest.mkdir(parents=True,exist_ok=False)
    for row in rows:
        task=dest/"tasks"/row["task_id"]
        grade=dest/"grading"/row["task_id"]
        task.mkdir(parents=True); grade.mkdir(parents=True)
        (task/"task.json").write_text(json.dumps({k:row[k] for k in ("task_id","prompt","occupation","sector","reference_files")},ensure_ascii=False))
        (grade/"grading.json").write_text(json.dumps({k:v for k,v in row.items() if k not in ("prompt","reference_files")},ensure_ascii=False))
        for field,target in (("reference_files",task),("deliverable_files",grade)):
            for name in row.get(field) or []:
                p=PurePosixPath(name)
                if p.is_absolute() or ".." in p.parts or p.parts[0]!=field: raise ValueError(name)
                out=target/name; out.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(snapshot/name,out)
    (dest/"source.json").write_text(json.dumps(source,indent=2)+"\n")
    print(f"Saved 220 Gold tasks to {dest}")


if __name__ == "__main__":
    main()
