"""Classify actual test reports before interpreting uvx command exit codes."""
import json
from pathlib import Path
import re


def verifier_state(trial):
    """pytest failures are test outcomes; missing setup is infrastructure failure."""
    folder = Path(trial) / "verifier"
    events = []
    event_log = folder / "tb21-setup-events.tsv"
    if event_log.exists():
        for line in event_log.read_text(errors="replace").splitlines():
            fields = line.split("\t", 3)
            if len(fields) == 4:
                events.append(dict(zip(("time", "tool", "command", "exit_code"), fields)))
    failed_commands = [e for e in events if e["exit_code"] != "0"]
    report = folder / "ctrf.json"
    summary = {}
    if report.exists():
        try:
            summary = json.loads(report.read_text()).get("results", {}).get("summary", {})
        except (ValueError, AttributeError):
            pass
    stdout = folder / "test-stdout.txt"
    text = stdout.read_text(errors="replace") if stdout.exists() else ""
    tested = int(summary.get("tests", 0)) > 0
    if tested:
        status = "tests failed" if summary.get("failed", 0) else "tests passed"
    elif (folder / "setup-status.json").exists():
        setup = json.loads((folder / "setup-status.json").read_text())
        status = ("dependency setup failed" if setup.get("status") == "failed"
                  else "test runner failed before tests completed")
    elif failed_commands or "Read-only file system" in text:
        status = "dependency setup failed"
    else:
        status = "tests not confirmed"
    # Only non-test commands can identify a dependency installation failure.
    setup_failures = [
        e for e in failed_commands
        if e["tool"] not in ("uvx", "pytest") and not tested
    ]
    if not tested and failed_commands:
        setup_failures = failed_commands
    return {
        "status": status, "tests_started": tested or bool(re.search(r"collected \d+ items?", text)),
        "tests_completed": tested, "test_summary": summary,
        "command_failures": setup_failures,
        "command_exit_events": failed_commands, "setup_log_exists": event_log.exists(),
    }
