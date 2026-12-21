"""按阶段独立判分，评分只读取宿主机保存的提交。"""
import json
from pathlib import Path

import pytest

try:
    from . import v2_checks
except ImportError:
    import v2_checks

PRIVATE = Path("/tests/v2-private")
CONFIG = json.loads((PRIVATE / "stage.json").read_text())
HISTORY = Path("/app/.v2-submitted")


def grade(directory, stage):
    v2_checks.check(PRIVATE, directory, stage)
    # 某些题需要在评分容器中重跑提交程序。宿主机阶段校验只读取结果。
    if hasattr(v2_checks, "check_runtime"):
        v2_checks.check_runtime(PRIVATE, directory, stage)


@pytest.mark.skipif(CONFIG["interactive"], reason="在交互版本中逐阶段评分")
def test_v2_initial():
    grade(Path(CONFIG["outputs"][0]).parent, 1)


@pytest.mark.skipif(not CONFIG["interactive"], reason="一次提交版本")
def test_v2_stage_one():
    assert int((HISTORY / "completed").read_text()) >= 1
    grade(HISTORY / "1", 1)


@pytest.mark.skipif(not CONFIG["interactive"], reason="一次提交版本")
def test_v2_stage_two():
    assert int((HISTORY / "completed").read_text()) == 2
    grade(HISTORY / "2", 2)
