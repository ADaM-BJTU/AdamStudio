#!/usr/bin/env python3
"""Materialize a fixed LiveCodeBench release for generation and native scoring."""
import json
import sys
import ast
import concurrent.futures
import requests
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    source = json.loads((root/"configs/sources.lock.json").read_text())["livecodebench"]
    base=f"https://huggingface.co/datasets/{source['dataset']}/resolve/{source['dataset_revision']}/"
    response=requests.get(base+'code_generation_lite.py',timeout=30)
    response.raise_for_status()
    # Read the official release-to-file mapping without executing dataset code.
    tree=ast.parse(response.text)
    allowed=next(ast.literal_eval(node.value) for node in tree.body if isinstance(node,ast.Assign)
                 and any(isinstance(t,ast.Name) and t.id=='ALLOWED_FILES' for t in node.targets))
    filenames=allowed[source['release']]
    cache=root/'cache/livecodebench'; cache.mkdir(parents=True,exist_ok=True)
    def fetch(filename):
        path=cache/filename
        if not path.exists():
            with requests.get(base+filename,stream=True,timeout=60) as stream:
                stream.raise_for_status()
                partial=path.with_suffix('.part')
                with partial.open('wb') as out:
                    for chunk in stream.iter_content(1024*1024): out.write(chunk)
                partial.replace(path)
        print('Downloaded',filename,flush=True)
        # Large releases contain multi-gigabyte tests; avoid a second whole-file string.
        with path.open(encoding='utf-8') as stream:
            return [json.loads(line) for line in stream if line.strip()]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        rows=[row for group in pool.map(fetch,filenames) for row in group]
    if len(rows)!=len({row['question_id'] for row in rows}): raise ValueError('Duplicate question IDs')
    target = root/"benchmarks/livecodebench/datasets/raw"
    target.mkdir(parents=True, exist_ok=True)
    for name, data in (("problems.json", rows), ("source.json", source)):
        path = target/name
        with path.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
    print(f"Saved {len(rows)} questions to {target}")


if __name__ == "__main__":
    main()
