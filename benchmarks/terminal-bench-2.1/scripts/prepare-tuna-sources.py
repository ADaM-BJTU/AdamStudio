#!/usr/bin/env python3
"""Stage selected tasks and rewrite package sources in setup files."""
from pathlib import Path
import os
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tb21_acp.config import load_settings


def prepare_tasks(source, destination, tasks, settings):
    """Reuse data with hardlinks; replace edited files to preserve source inodes."""
    destination.mkdir(parents=True, exist_ok=True)
    replacements = (
        ("https://pypi.org/simple", settings["pypi_index_url"]),
        ("https://pypi.python.org/simple", settings["pypi_index_url"]),
        ("http://deb.debian.org/debian-security", settings["apt_security_mirror"]),
        ("https://deb.debian.org/debian-security", settings["apt_security_mirror"]),
        ("http://security.debian.org/debian-security", settings["apt_security_mirror"]),
        ("https://security.debian.org/debian-security", settings["apt_security_mirror"]),
        ("http://deb.debian.org/debian", settings["apt_mirror"]),
        ("https://deb.debian.org/debian", settings["apt_mirror"]),
        ("http://archive.ubuntu.com/ubuntu", settings["ubuntu_mirror"]),
        ("https://archive.ubuntu.com/ubuntu", settings["ubuntu_mirror"]),
        ("http://security.ubuntu.com/ubuntu", settings["ubuntu_mirror"]),
        ("https://security.ubuntu.com/ubuntu", settings["ubuntu_mirror"]),
    )
    changed = []
    for task in tasks:
        target = destination / task
        subprocess.run(["cp", "-al", str(source / task), str(target)], check=True)
        # Limit edits to environment setup and verifier shell entry points.
        candidates = [p for p in (target / "environment").rglob("*")
                      if p.name == "Dockerfile" or p.suffix in {".sh", ".yaml", ".yml"}]
        candidates += list((target / "tests").glob("*.sh"))
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            marker = "# Dependencies are ready; preserve original pytest and reward commands below."
            setup, separator, tests = text.partition(marker) if path.parent.name == "tests" else (text, "", "")
            updated = setup
            for before, after in replacements:
                updated = updated.replace(before, after)
            updated += separator + tests
            if updated == text:
                continue
            temporary = path.with_name(path.name + ".tuna-tmp")
            temporary.write_text(updated, encoding="utf-8")
            temporary.chmod(path.stat().st_mode & 0o777)
            os.replace(temporary, path)
            changed.append(str(path.relative_to(destination)))
    return changed


if __name__ == "__main__":
    import json
    source, destination, *tasks = sys.argv[1:]
    print(json.dumps(prepare_tasks(Path(source), Path(destination), tasks, load_settings()), indent=2))
