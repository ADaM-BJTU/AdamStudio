"""在 V2 评分之前检查原题要求和独立样本。"""
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time



def run(command, **kwargs):
    kwargs.setdefault("timeout", 240)
    return subprocess.run(command, check=True, **kwargs)


def native_env(private, work):
    """让镜像 Python 使用已缓存的 pytest，保留镜像自带的科学计算依赖。"""
    path_file = private / "native-python-paths.json"
    paths = json.loads(path_file.read_text()) if path_file.exists() else []
    return dict(os.environ, PYTHONPATH=os.pathsep.join([str(work), *paths]),
                PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", OMP_NUM_THREADS="1")


def cancel_after_start(process):
    """等两个任务实际启动，再发送原题使用的 SIGINT。"""
    output = b""
    deadline = time.monotonic() + 30
    while output.count(b"Task started.\n") < 2:
        remaining = max(0, deadline - time.monotonic())
        ready, _, _ = select.select([process.stdout], [], [], remaining)
        assert ready, "Expected two running tasks before SIGINT"
        chunk = os.read(process.stdout.fileno(), 4096)
        assert chunk, "Task process exited before SIGINT"
        output += chunk
    process.send_signal(signal.SIGINT)
    return output


def check_original(config, private, directory, stage):
    task = config["task"]
    if task == "cancel-async-tasks":
        with TemporaryDirectory() as folder:
            work = Path(folder)
            shutil.copyfile(directory / "run.py", work / "run.py")
            fixture = Path("/tests/test.py").read_text().replace("import asyncio", "import asyncio\nimport os")
            fixture = fixture.replace("        await asyncio.sleep(2)",
                                      '        if os.environ.get("TB21_CANCEL_AFTER_START"):\n'
                                      '            await asyncio.Event().wait()\n'
                                      '        await asyncio.sleep(2)')
            (work / "test.py").write_text(fixture)
            text = Path("/tests/test_outputs.py").read_text().replace("/app/run.py", str(work / "run.py"))
            timing, marker, cancellation = text.partition("def test_tasks_cancel_below_max_concurrent")
            # 直接断言任务重叠与串行顺序，容器启动和 I/O 用时不参与并发判断。
            timing = timing.replace("timeout=5,  # Each task takes 3 seconds to run.", "timeout=30,")
            timing = timing.replace("timeout=10,", "timeout=30,")
            timing = timing.replace('assert stdout.count("Task started.") == 2',
                                    'assert stdout.count("Task started.") == 2\n'
                                    '    assert stdout.splitlines()[:2] == ["Task started."] * 2', 1)
            timing = timing.replace('assert elapsed >= 6,',
                                    'assert stdout.index("Cleaned up.") < stdout.rindex("Task started.")\n'
                                    '    assert elapsed >= 6,')
            cancellation = cancellation.replace('            "python",', '            "python",\n            "-u",')
            cancellation = cancellation.replace("        stdout=subprocess.PIPE,",
                                                  '        env=dict(os.environ, TB21_CANCEL_AFTER_START="1"),\n'
                                                  "        stdout=subprocess.PIPE,")
            cancellation = cancellation.replace("    time.sleep(0.5)\n    proc.send_signal(signal.SIGINT)", "")
            cancellation = cancellation.replace("stdout, stderr = proc.communicate(timeout=5)",
                                                  "started = cancel_after_start(proc)\n"
                                                  "        stdout, stderr = proc.communicate(timeout=30)\n"
                                                  "        stdout = started + stdout")
            (work / "test_native.py").write_text(
                "import os\nfrom v21_grade import cancel_after_start\n" + timing + marker + cancellation
            )
            run([sys.executable, "-m", "pytest", "-q", "test_native.py"], cwd=work,
                env=dict(os.environ, PYTHONPATH="/tests"))
    elif task == "schemelike-metacircular-eval":
        with TemporaryDirectory() as folder:
            work = Path(folder)
            shutil.copyfile(directory / "eval.scm", work / "eval.scm")
            shutil.copyfile("/app/interp.py", work / "interp.py")
            # 原测试的解释器路径改为本阶段提交的源码。
            text = Path("/tests/test_outputs.py").read_text()
            (work / "test_native.py").write_text(text.replace("/app/eval.scm", str(work / "eval.scm")))
            run([sys.executable, "-m", "pytest", "-q", "test_native.py"], cwd=work)
    elif task == "regex-log":
        if config["profile"] == "interaction":
            with TemporaryDirectory() as folder:
                work = Path(folder)
                name = "regex.txt"
                text = Path("/tests/test_outputs.py").read_text()
                (work / "test_native.py").write_text(text.replace("/app/regex.txt", str(directory / name)))
                run([sys.executable, "-m", "pytest", "-q", "test_native.py"], cwd=work)
        if config["profile"] != "interaction":
            pattern = re.compile((directory / "regex.txt").read_text().strip(), re.MULTILINE)
            for line, expected in json.loads((private / "regex-coverage.json").read_text()):
                assert pattern.findall(line) == expected, line
    elif task in ("constraints-scheduling", "overfull-hbox", "llm-inference-batching-scheduler"):
        check_inputs(task, private, directory, stage, config["interactive"])
    elif task == "prove-plus-comm":
        artifact = directory / "plus_comm.vo"
        assert artifact.is_file() and artifact.stat().st_size
        with TemporaryDirectory() as folder:
            work = Path(folder)
            shutil.copyfile(artifact, work / artifact.name)
            (work / "validate.v").write_text(
                "Require Import plus_comm.\n"
                "Definition theorem_check : forall n m : nat, n + m = m + n := plus_comm.\n"
                "Print Assumptions theorem_check.\n"
            )
            output = run(["coqc", "validate.v"], cwd=work, capture_output=True, text=True).stdout
            assert "Closed under the global context" in output
    elif task == "largest-eigenval":
        try:
            from .v2_checks import verify
        except ImportError:
            from v2_checks import verify
        with TemporaryDirectory() as folder:
            work = Path(folder)
            source, output = work / "matrices.json", work / "result.json"
            matrices = json.loads((private / "native-matrices.json").read_text())
            source.write_text(json.dumps(matrices))
            run([sys.executable, str(private / "probe.py"), str(directory / "eigen.py"), str(source), str(output)])
            verify(json.loads(output.read_text()), matrices)
    elif task == "video-processing":
        with TemporaryDirectory() as folder:
            analyzer = Path("/app/jump_analyzer.py")
            output = Path("/app/output.toml")
            backups = Path(folder)
            # 原生测试要求写入 /app/output.toml。逐阶段重跑后恢复本轮产物。
            for path in (analyzer, output):
                shutil.copyfile(path, backups / path.name)
            try:
                submitted = directory / analyzer.name
                if submitted != analyzer:
                    shutil.copyfile(submitted, analyzer)
                run(["/usr/local/bin/python3", "-m", "pytest", "-q", "/tests/test_outputs.py"],
                    cwd="/app", env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
            finally:
                for path in (analyzer, output):
                    shutil.copyfile(backups / path.name, path)
    elif task == "fix-code-vulnerability":
        with TemporaryDirectory() as folder:
            work = Path(folder)
            for name in ("bottle.py", "report.jsonl"):
                shutil.copyfile(directory / name, work / name)
            text = Path("/tests/test_outputs.py").read_text()
            text = text.replace('open("/app/report.jsonl"', 'open("report.jsonl"')
            text = text.replace('Path("/app/report.jsonl")', 'Path("report.jsonl")')
            text = text.replace('open("/app/bottle.py"', 'open("bottle.py"')
            text = text.replace('Path("/app/bottle.py")', 'Path("bottle.py")')
            (work / "test_native.py").write_text(text)
            run([sys.executable, "-m", "pytest", "-q", "test_native.py"], cwd=work,
                env=dict(os.environ, PYTHONPATH=str(work)))
    elif task == "extract-elf":
        try:
            from .v2_checks import verify
        except ImportError:
            from v2_checks import verify
        ordinary = Path("/app/.v21-ordinary-elf")
        actual = run(["node", str(directory / "extract.js"), str(ordinary)],
                     capture_output=True, text=True).stdout
        expected = run(["node", str(private / "extract-reference.js"), str(ordinary)],
                       capture_output=True, text=True).stdout
        verify(json.loads(actual), json.loads(expected), False)
    elif task == "portfolio-optimization":
        with TemporaryDirectory() as folder:
            work = Path(folder)
            for name in ("portfolio_optimized.py", "portfolio_optimized.c"):
                shutil.copyfile(directory / name, work / name)
            shutil.copyfile("/app/setup.py", work / "setup.py")
            shutil.copyfile("/tests/portfolio_baseline_protected.py", work / "portfolio_baseline_protected.py")
            text = Path("/tests/test_outputs.py").read_text().replace('"/app"', repr(str(work)))
            (work / "test_native.py").write_text(text)
            # 用镜像中的 Python 编译扩展，沿用原题安装的 NumPy 和编译环境。
            executable = "/usr/local/bin/python3"
            env = native_env(private, work)
            run([executable, "setup.py", "build_ext", "--inplace"], cwd=work, env=env)
            # 原生用例保留 5000/6000/8000 规模、1e-10 精度和 1.2 倍加速要求。
            run([executable, "-m", "pytest", "-q", "test_native.py"], cwd=work,
                env=env, timeout=3600)
    elif task == "sam-cell-seg":
        with TemporaryDirectory() as folder:
            work = Path(folder)
            shutil.copyfile(directory / "convert_masks.py", work / "convert_masks.py")
            for name in ("test_metadata.csv", "test_img.png", "correct_output.csv"):
                shutil.copyfile(Path("/tests") / name, work / name)
            (work / "mobile_sam.pt").symlink_to("/app/mobile_sam.pt")
            # 与参考解和 Agent 一样使用镜像的 Python，复用 CPU 安装脚本注册的包。
            executable = "/usr/local/bin/python3"
            text = Path("/tests/test_outputs.py").read_text().replace("/app/", str(work) + "/")
            text = text.replace('        "python",', f'        {executable!r},')
            (work / "test_native.py").write_text(text)
            # 原生测试重新运行提交脚本，逐项检查形状、IoU、非矩形、重叠和连通性。
            env = dict(os.environ, PYTHONPATH=str(work), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                       OMP_NUM_THREADS="1")
            run([executable, "-m", "pytest", "-q", "test_native.py"], cwd=work,
                env=env, timeout=7200)
    elif task == "sparql-university":
        with TemporaryDirectory() as folder:
            work = Path(folder)
            text = Path("/tests/test_outputs.py").read_text()
            text = text.replace("/app/solution.sparql", str(directory / "solution.sparql"))
            (work / "test_native.py").write_text(text)
            run([sys.executable, "-m", "pytest", "-q", "test_native.py"], cwd=work,
                env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(private / ".v2-rdf"),
                                                               os.environ.get("PYTHONPATH", "")])))


def check_inputs(task, private, directory, stage, interactive):
    if task == "constraints-scheduling":
        names = [path.name for path in (private / "calendars-1").glob("*.ics")]
        for name in names:
            original = private / "calendars-1" / name
            assert Path("/app", name).read_bytes() == original.read_bytes(), name
            if interactive:
                assert (directory / name).read_bytes() == (private / f"calendars-{stage}" / name).read_bytes()
    elif task == "overfull-hbox":
        for name in ("main.tex", "synonyms.txt"):
            source = private / ("layout-1.tex" if name == "main.tex" else name)
            assert (Path("/app") / name).read_bytes() == source.read_bytes(), name
        layout = directory / "v2-layout.tex" if interactive else Path("/app/v2-layout.tex")
        assert layout.read_bytes() == (private / f"layout-{stage}.tex").read_bytes()
    else:
        active = directory if interactive else Path("/app/task_file/input_data")
        for f in (private / f"requests-{stage}").glob("*.jsonl"):
            assert (active / f.name).read_bytes() == f.read_bytes(), f.name
