#!/usr/bin/env python3
"""Prepare local task setup scripts while preserving their test and reward logic."""
import argparse
import json
from pathlib import Path
import re
import shutil

BENCH = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks-file", type=Path, required=True)
    parser.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args()
    backup = args.backup.resolve()
    backup.relative_to(BENCH)
    backup.mkdir(parents=True, exist_ok=True)
    changed = []
    for task in args.tasks_file.read_text().splitlines():
        task = task.strip()
        if not task or task.startswith("#"):
            continue
        script = BENCH / "datasets/tasks" / task / "tests/test.sh"
        script.resolve().relative_to(BENCH / "datasets")
        original = script.read_text()
        if "# TB21 verifier setup boundary" in original:
            continue
        # The exact original script is retained under this repair's output folder.
        saved = backup / task / "test.sh"
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(script, saved)
        marker = re.search(r"^(?:uvx\s*\\|(?:python(?:3)? -m )?pytest\b)", original, re.M)
        if not marker:
            raise RuntimeError("Review nonstandard verifier before changing it: " + task)
        setup = original[:marker.start()]
        tests = original[marker.start():]
        setup = setup.replace(
            "curl -LsSf https://astral.sh/uv/0.9.5/install.sh | sh",
            "source /opt/tb21/scripts/verifier-bootstrap.sh",
        )
        setup = setup.replace("source $HOME/.local/bin/env", "")
        setup = setup.replace(
            "#!/bin/bash",
            "#!/bin/bash\n"
            "# TB21 verifier setup boundary: setup errors leave reward unset.\n"
            "set -Ee -o pipefail\n"
            "mkdir -p /logs/verifier\n"
            "trap 'printf \"{\\\"status\\\":\\\"failed\\\",\\\"stage\\\":\\\"setup\\\"}\\n\" "
            "> /logs/verifier/setup-status.json' ERR\n",
            1,
        )
        if task == "qemu-alpine-ssh":
            # Fetch security indexes/packages over HTTPS and bypass stale proxy caches.
            setup = setup.replace(
                "# Install curl",
                "# Refresh Debian repositories over TLS for security-package rotation.\n"
                "sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list\n"
                "# Install curl",
                1,
            )
        boundary = (
            "# Dependencies are ready; preserve original pytest and reward commands below.\n"
            "printf '{\"status\":\"ready\",\"stage\":\"tests\"}\\n' > /logs/verifier/setup-status.json\n"
            "trap - ERR\nset +e\n\n"
        )
        updated = setup + boundary + tests
        assert updated.endswith(tests), "Native scoring suffix must be retained"
        script.write_text(updated)
        changed.append({"task": task, "script": str(script), "backup": str(saved),
                        "test_and_reward_suffix_preserved": True})
    manifest = backup / "setup-script-changes.json"
    manifest.write_text(json.dumps(changed, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(changed, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
