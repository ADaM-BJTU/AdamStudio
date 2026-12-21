"""Point copied environment launchers at the Python shipped in this project."""
import argparse
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
wb = root / "benchmarks/workbuddy"
python = root / "runtime/python/bin/python3.12"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("venvs", nargs="*", type=Path, help="Relocate only the listed virtual environments")
args = parser.parse_args()
if args.venvs:
    venvs = [root / path for path in args.venvs]
else:
    benchmark_dir = root / "benchmarks"
    venvs = [root / ".venvs/control", benchmark_dir / "jobbench/upstream/harbor/.venv",
             benchmark_dir / "skillsbench-v1.1/skillsbench/.venv"]
    venvs.extend(sorted(benchmark_dir.glob("*/.venv*")))
    venvs = [venv for venv in venvs if (venv / "pyvenv.cfg").is_file()]

for venv in venvs:
    # Python entry-point scripts embed their installation location in the launcher.
    for launcher in (venv / "bin").iterdir():
        if launcher.is_symlink() and launcher.name.startswith("python"):
            launcher.unlink()
            launcher.symlink_to(python)
        elif launcher.is_file() and not launcher.is_symlink():
            raw = launcher.read_bytes()
            if raw.startswith(b"#!"):
                old_path = raw.splitlines()[0]
                if b"python" in old_path or b"'''exec'" in raw[:600]:
                    if b"'''exec'" in raw[:600]:
                        raw = b"#!/bin/sh\n'''exec' '" + str(venv / "bin/python").encode() + b"' \"$0\" \"$@\"\n' '''\n" + raw.split(b"\n", 3)[3]
                    else:
                        raw = b"#!" + str(venv / "bin/python").encode() + b"\n" + raw.split(b"\n", 1)[1]
                    launcher.write_bytes(raw)
    cfg = venv / "pyvenv.cfg"
    rows = cfg.read_text().splitlines()
    cfg.write_text("\n".join(
        f"home = {python.parent}" if row.startswith("home = ") else
        f"base-executable = {python}" if row.startswith("base-executable = ") else row
        for row in rows if not row.startswith(("command = ", "executable = "))
    ) + "\n")
    # bench.py imports its local source tree directly; remove copied editable registrations.
    for marker in (venv / "lib/python3.12/site-packages").glob("*.pth"):
        lines = marker.read_text().splitlines()
        retained = [line for line in lines if not (Path(line).is_absolute() and Path(line).name == "src" and not Path(line).exists())]
        if retained != lines:
            marker.write_text("\n".join(retained) + "\n")
    # Copied activation scripts retain the original VIRTUAL_ENV prefix.
    for launcher in (venv / "bin").glob("activate*"):
        launcher.unlink()

if not args.venvs:
    for path in (wb / "configs/jobs").glob("*.yaml"):
        if path.stem not in {"code", "office", "web"}:
            continue
        job = json.loads(path.read_text())
        job["jobs_dir"] = str(wb / "output" / path.stem / "native")
        path.write_text(json.dumps(job, indent=2) + "\n")

