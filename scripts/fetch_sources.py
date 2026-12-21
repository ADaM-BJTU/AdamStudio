#!/usr/bin/env python3
"""Download immutable upstream archives via the machine's configured network."""
import argparse
import json
import os
import shutil
import tarfile
import requests
from pathlib import Path


def fetch(root, names):
    lock = json.loads((root/"configs/sources.lock.json").read_text())
    benchmarks = json.loads((root/"configs/benchmarks.json").read_text())
    # Match the source directories used by task selection and the native runner.
    locations = {spec["source"]: spec["source_dir"] for spec in benchmarks.values() if "source_dir" in spec}
    for name in names:
        spec = lock[name]
        target = root / locations[name]
        if target.exists():
            saved = json.loads((target/".baseline-source.json").read_text())
            if saved != spec: raise ValueError(f"Source version mismatch: {name}")
            print(name, "already pinned"); continue
        archive = root/"cache"/(name+"-"+spec["commit"]+".tar.gz")
        archive.parent.mkdir(parents=True, exist_ok=True)
        if not archive.exists():
            with requests.get(f"https://codeload.github.com/{spec['repository']}/tar.gz/{spec['commit']}", stream=True, timeout=60) as response:
                response.raise_for_status()
                partial = archive.with_suffix(".part")
                with partial.open("wb") as out:
                    for chunk in response.iter_content(1024*1024): out.write(chunk)
                partial.replace(archive)
        stage = target.with_name(target.name + ".extract")
        stage.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive) as tar:
            # Windows needs extended paths for deeply nested native Skill packages.
            extraction_path = ("\\\\?\\" + str(stage.resolve())) if os.name == "nt" else stage
            tar.extractall(extraction_path, filter="data")
        package, = stage.iterdir()
        package.rename(target)
        stage.rmdir()
        (target/".baseline-source.json").write_text(json.dumps(spec,indent=2)+"\n")
        print(name, spec["commit"], flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names",nargs="*",default=["jobbench","terminal20","terminal21","skillsbench","livecodebench"])
    args=parser.parse_args()
    fetch(Path(__file__).resolve().parents[1],args.names)
