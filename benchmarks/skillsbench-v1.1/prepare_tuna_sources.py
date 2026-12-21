#!/usr/bin/env python3
"""为单次运行的临时任务副本统一切换国内镜像地址。"""

from __future__ import annotations

import os
import sys
from pathlib import Path


REPLACEMENTS = (
    ("https://pypi.org/simple", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("https://pypi.python.org/simple", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("http://deb.debian.org/debian", "http://mirrors.tuna.tsinghua.edu.cn/debian"),
    ("http://security.debian.org/debian-security", "http://mirrors.tuna.tsinghua.edu.cn/debian-security"),
    ("http://archive.ubuntu.com/ubuntu", "http://mirrors.tuna.tsinghua.edu.cn/ubuntu"),
    ("http://security.ubuntu.com/ubuntu", "http://mirrors.tuna.tsinghua.edu.cn/ubuntu"),
    ("https://deb.debian.org/debian", "https://mirrors.tuna.tsinghua.edu.cn/debian"),
    ("https://security.debian.org/debian-security", "https://mirrors.tuna.tsinghua.edu.cn/debian-security"),
    ("https://archive.ubuntu.com/ubuntu", "https://mirrors.tuna.tsinghua.edu.cn/ubuntu"),
    ("https://security.ubuntu.com/ubuntu", "https://mirrors.tuna.tsinghua.edu.cn/ubuntu"),
    ("https://dlcdn.apache.org/", "https://mirrors.tuna.tsinghua.edu.cn/apache/"),
)


def rewrite_file(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return False

    updated = text
    for source, target in REPLACEMENTS:
        updated = updated.replace(source, target)
    if updated == text:
        return False

    # 临时任务副本通常由硬链接组成，原子替换确保不改动题库源文件。
    temporary = path.with_name(f".{path.name}.tuna.tmp")
    temporary.write_text(updated, encoding="utf-8")
    os.replace(temporary, path)
    return True


def main() -> int:
    if len(sys.argv) != 2:
        print(f"用法: {sys.argv[0]} <staged-task-dir>", file=sys.stderr)
        return 2

    task_dir = Path(sys.argv[1]).resolve()
    changed = 0
    for root_name in ("environment", "verifier"):
        root = task_dir / root_name
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.is_file() and path.stat().st_size <= 2_000_000 and rewrite_file(path):
                changed += 1
    print(f"TUNA source rewrites: {changed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
