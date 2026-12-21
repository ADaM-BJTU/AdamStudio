"""Convert public task inputs into Harbor packages without exposing grading data."""
import json
import re
import shutil
from pathlib import Path
from .core import read_json, write_json


def safe_id(value):
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value) or value in (".", ".."):
        raise ValueError(f"Invalid task ID: {value!r}")
    return value


def write_task_config(task, name, source_id):
    # LCB code generation may call the model but cannot browse for solutions.
    # Harbor applies this after environment/agent installation; job config adds the model host.
    agent_network='network_mode = "allowlist"\nallowed_hosts = []\n' if name.startswith('lcb-') else ''
    (task/"task.toml").write_text(
        'schema_version = "1.3"\n[task]\nname = ' + json.dumps("baseline/" + name) + '\n'
        '[metadata]\nsource_id = ' + json.dumps(source_id) + '\n'
        '[agent]\ntimeout_sec = 3600.0\n' + agent_network +
        '[verifier]\ntimeout_sec = 600.0\n'
        '[environment]\ncpus = 2\nmemory_mb = 4096\nbuild_timeout_sec = 1200.0\nnetwork_mode = "public"\n', encoding="utf-8")


def task_package(root, name, instruction, source_id, document_tools=False):
    # 为 Harbor 生成统一容器布局，输入和交付物放在不同目录。
    task = root / safe_id(name)
    task.mkdir(parents=True, exist_ok=False)
    (task/"environment/input").mkdir(parents=True)
    (task/"instruction.md").write_text(instruction, encoding="utf-8")
    write_task_config(task,name,source_id)
    packages = "git curl bash ca-certificates"
    pip = ""
    if document_tools:
        packages += " libreoffice poppler-utils tesseract-ocr fonts-dejavu-core ffmpeg"
        pip = "RUN pip install --no-cache-dir pandas==2.2.3 openpyxl==3.1.5 python-docx==1.1.2 python-pptx==1.0.2 pypdf==5.4.0 pillow==11.1.0 matplotlib==3.10.1 reportlab==4.3.1\n"
    (task/"environment/Dockerfile").write_text(
        "FROM python:3.12-slim-bookworm\n"
        f"RUN apt-get update && apt-get install -y --no-install-recommends {packages} && rm -rf /var/lib/apt/lists/*\n" + pip +
        "WORKDIR /workspace\nCOPY input/ /workspace/reference_files/\nRUN mkdir -p /workspace/output\n", encoding="utf-8")
    return task


def prepare_gdpval(source, destination):
    """Read the earlier Gold extraction: tasks/<id>/task.json plus reference files."""
    source, destination = Path(source), Path(destination)
    rows = []
    for record in sorted(source.glob("tasks/*/task.json")):
        row = read_json(record)
        task_id = safe_id(row["task_id"])
        instruction = row["prompt"] + "\n\nReference files are under /workspace/reference_files. Save final deliverables in /workspace/output.\n"
        task = task_package(destination, task_id, instruction, task_id, document_tools=True)
        # 容器只拿题目和参考附件，rubric 与参考交付物留在原始数据目录。
        for value in row.get("reference_files", []):
            rel = Path(value)
            if rel.is_absolute() or ".." in rel.parts or rel.parts[0] != "reference_files":
                raise ValueError(f"Invalid reference path: {value}")
            original = (record.parent/rel).resolve()
            original.relative_to(record.parent.resolve())
            if not original.is_file():
                raise FileNotFoundError(original)
            target = task/"environment/input"/Path(*rel.parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
        rows.append({"task_id": task_id, "source_id": task_id, "occupation": row.get("occupation")})
    if not rows:
        raise ValueError("No GDPval tasks found")
    write_json(destination/"manifest.json", {"benchmark": "gdpval", "task_count": len(rows), "tasks": rows,
               "grading": "external", "agent_inputs": "prompt_and_reference_files_only"})
    return len(rows)


def prepare_lcb(rows_path, destination):
    """Only the statement, starter code and public examples enter the agent image."""
    rows, destination = read_json(rows_path), Path(destination)
    records = []
    ids = [str(row["question_id"]) for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate LiveCodeBench question_id")
    for row in sorted(rows, key=lambda r: str(r["question_id"])):
        source_id = safe_id(row["question_id"])
        name = "lcb-" + source_id
        public = row.get("public_test_cases", "[]")
        if isinstance(public, str):
            public = json.loads(public)
        prompt = row["question_content"] + "\n\nStarter code:\n```python\n" + (row.get("starter_code") or "") + "\n```\n"
        prompt += "\nPublic examples:\n" + json.dumps(public, ensure_ascii=False)
        prompt += "\n\nWrite the final Python solution to /workspace/output/solution.py. Keep the required input/output or function interface.\n"
        task_package(destination, name, prompt, source_id)
        records.append({"task_id": name, "source_id": source_id})
    write_json(destination/"manifest.json", {"benchmark": "livecodebench", "task_count": len(records), "tasks": records,
               "grading": "native_lcb_codegen_metrics", "agent_inputs": "public_fields_only"})
    return len(records)
