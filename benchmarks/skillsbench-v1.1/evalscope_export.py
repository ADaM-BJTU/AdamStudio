#!/usr/bin/env python3
"""把 BenchFlow ACP 轨迹导出为 EvalScope JSONL。

- 扫描 output/**/trajectory/acp_trajectory.jsonl
- 读取对应的 prompts.json 和 result.json
- 把 ACP 轨迹、最终回复、模型、得分写成 EvalScope JSONL
- 监听时根据轨迹文件的修改时间和大小刷新
- 使用临时文件原子替换，前端读取时不会看到半个文件
- 原始 BenchFlow 结果完全不改

"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class EvalScopeExporter:
    """扫描结果、转换轨迹，并维护 EvalScope 派生文件。"""

    def __init__(self, source: Path, destination: Path) -> None:
        self.source = source
        self.destination = destination

    @staticmethod
    def _read_json(path: Path, default: Any) -> Any:
        # 结果文件可能仍在生成，下一轮监听会再次读取。
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    @staticmethod
    def _read_events(path: Path) -> list[dict[str, Any]]:
        # ACP 轨迹是一行一个 JSON 事件，未完成的行直接等待下一轮。
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        events = []
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        return events

    @staticmethod
    def _answer(events: list[dict[str, Any]]) -> str:
        return "\n".join(
            event["text"]
            for event in events
            if event.get("type") == "agent_message"
            and isinstance(event.get("text"), str)
        ).strip()

    @staticmethod
    def _is_numeric_reward(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def _rollout_identity(self, rollout: Path, result: dict[str, Any] | None = None) -> dict[str, Any]:
        """读取排除记录也需要的题目和模型标识。"""
        result = result if isinstance(result, dict) else self._read_json(rollout / "result.json", {})
        config = self._read_json(rollout / "config.json", {})
        task = result.get("task_name") or rollout.name.split("__", 1)[0]
        model = result.get("model") or config.get("model") or result.get("agent") or "unknown"
        return {
            "source_rollout": rollout.relative_to(self.source).as_posix(),
            "task_name": task,
            "model": model,
        }

    @staticmethod
    def _frontmatter_value(frontmatter: str, key: str) -> str | None:
        match = re.search(rf"^\s*{re.escape(key)}:\s*([^\n]+)$", frontmatter, re.MULTILINE)
        if not match:
            return None
        value = match.group(1).strip().strip("'\"")
        return value or None

    @staticmethod
    def _frontmatter_list(frontmatter: str, key: str) -> list[str]:
        match = re.search(
            rf"^\s*{re.escape(key)}:\s*\n((?:\s+-\s+[^\n]+\n?)*)",
            frontmatter,
            re.MULTILINE,
        )
        if not match:
            return []
        return [item.strip()[2:].strip("'\"") for item in match.group(1).splitlines() if item.strip().startswith("-")]

    def _task_context(self, rollout: Path, result: dict[str, Any]) -> dict[str, Any]:
        """提取人工审阅需要的题目目标和任务分类。"""
        config = self._read_json(rollout / "config.json", {})
        raw_task_path = result.get("source", {}).get("path") or config.get("task_path")
        task_path = Path(raw_task_path) if isinstance(raw_task_path, str) else None
        if task_path is not None and not task_path.is_absolute():
            candidates = [base / task_path for base in (Path.cwd(), *Path.cwd().parents)]
            task_path = next((candidate for candidate in candidates if candidate.is_dir()), task_path)
        task_md = task_path / "task.md" if task_path and (task_path / "task.md").is_file() else None
        if task_md is None:
            return {"task_path": raw_task_path, "objective": "", "metadata": {}}
        text = task_md.read_text(encoding="utf-8", errors="replace")
        body = text
        if text.startswith("---"):
            parts = text.split("---", 2)
            body = parts[2] if len(parts) == 3 else text
            frontmatter = parts[1]
        else:
            frontmatter = ""
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", body) if part.strip()]
        objective = paragraphs[0] if paragraphs else ""
        metadata = {
            key: self._frontmatter_value(frontmatter, key)
            for key in ("difficulty", "category", "subcategory")
        }
        metadata.update({key: self._frontmatter_list(frontmatter, key) for key in ("task_type", "modality", "skill_type")})
        return {
            "task_path": str(task_md),
            "objective": objective[:1200],
            "metadata": {key: value for key, value in metadata.items() if value},
        }

    def _ctrf_context(self, rollout: Path) -> dict[str, Any]:
        """提取测试数量和失败断言，避免人工翻完整 pytest 日志。"""
        ctrf_path = rollout / "verifier" / "ctrf.json"
        ctrf = self._read_json(ctrf_path, {}) if ctrf_path.is_file() else {}
        summary = (ctrf.get("results") or {}).get("summary") or {}
        failed = []
        for test in (ctrf.get("results") or {}).get("tests") or []:
            if test.get("status") != "failed" and test.get("status") != "error":
                continue
            trace = str(test.get("trace") or test.get("message") or "").strip()
            failed.append({
                "name": test.get("name"),
                "status": test.get("status"),
                "message": trace[-1200:],
            })
        return {
            "tests": summary.get("tests"),
            "passed": summary.get("passed"),
            "failed": summary.get("failed"),
            "skipped": summary.get("skipped"),
            "failed_checks": failed,
        }

    def _review_record(
        self,
        rollout: Path,
        included: bool,
        reason: str,
        identity: dict[str, Any],
    ) -> dict[str, Any]:
        result = self._read_json(rollout / "result.json", {})
        reward = (result.get("rewards") or {}).get("reward")
        if included:
            review_status = "correct" if reward == 1 else "partial" if self._is_numeric_reward(reward) and reward > 0 else "incorrect"
            review_layer = "model_output"
        elif reason.startswith("agent_error") or reason in {"missing_result", "empty_trajectory"}:
            review_status = "infrastructure"
            review_layer = "execution"
        elif reason.startswith("verifier"):
            review_status = "infrastructure"
            review_layer = "verifier"
        else:
            review_status = "unscored"
            review_layer = "scoring"
        task_context = self._task_context(rollout, result)
        verifier = self._ctrf_context(rollout)
        failed_names = [item.get("name") for item in verifier["failed_checks"] if item.get("name")]
        diagnosis = reason if not included else (
            f"Verifier failed {', '.join(failed_names)}" if failed_names else f"reward={reward}"
        )
        return {
            **identity,
            "review_status": review_status,
            "review_layer": review_layer,
            "diagnosis": diagnosis,
            "task": task_context,
            "execution": {
                "error_category": result.get("error_category"),
                "error": result.get("error"),
            },
            "verifier": {
                "reward": reward,
                "error_category": result.get("verifier_error_category"),
                "error": result.get("verifier_error"),
                **verifier,
            },
            "evidence": {
                "result": str((rollout / "result.json").resolve()),
                "trajectory": str((rollout / "trajectory" / "acp_trajectory.jsonl").resolve()),
                "test_stdout": str((rollout / "verifier" / "test-stdout.txt").resolve()),
                "ctrf": str((rollout / "verifier" / "ctrf.json").resolve()),
            },
        }

    @staticmethod
    def _verifier_setup_failure(rollout: Path) -> bool:
        """识别 Verifier 尚未进入测试阶段就失败的记录。"""
        output = rollout / "verifier" / "test-stdout.txt"
        if not output.is_file():
            return False
        try:
            text = output.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if (rollout / "verifier" / "ctrf.json").is_file():
            return False
        if "test session starts" in text or "collected " in text:
            return False
        setup_errors = (
            "command not found",
            "No matching distribution found",
            "Failed to download",
            "Could not find a version that satisfies the requirement",
        )
        return any(marker in text for marker in setup_errors)

    def _classify_rollout(self, rollout: Path) -> tuple[bool, str, dict[str, Any]]:
        """决定一条轨迹是否进入模型能力报告。"""
        result_path = rollout / "result.json"
        result = self._read_json(result_path, {}) if result_path.is_file() else {}
        identity = self._rollout_identity(rollout, result)
        trajectory = rollout / "trajectory" / "acp_trajectory.jsonl"
        reward = (result.get("rewards") or {}).get("reward")

        if not result_path.is_file():
            return False, "missing_result", identity
        if result.get("error") is not None:
            category = result.get("error_category") or "unknown"
            error_text = str(result.get("error"))
            if category == "timeout" and error_text.startswith("Command timed out"):
                category = "command_timeout"
            elif category == "timeout" and "prompt exceeded wall-clock" in error_text:
                category = "prompt_timeout"
            return False, f"agent_error:{category}", identity
        if result.get("verifier_error") is not None:
            category = result.get("verifier_error_category") or "unknown"
            return False, f"verifier_error:{category}", identity
        if self._verifier_setup_failure(rollout):
            return False, "verifier_setup_failure", identity
        if not self._is_numeric_reward(reward):
            return False, "missing_reward", identity
        if not trajectory.is_file() or trajectory.stat().st_size == 0:
            return False, "empty_trajectory", identity
        return True, "scored", identity

    @staticmethod
    def _event_text(value: Any) -> str:
        """提取 ACP 工具结果里的文本，保留图片由 transcript 单独处理。"""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return "\n".join(
                text
                for item in value
                for text in [EvalScopeExporter._event_text(item)]
                if text
            )
        if isinstance(value, dict):
            if isinstance(value.get("text"), str):
                return value["text"]
            if isinstance(value.get("content"), (str, list, dict)):
                return EvalScopeExporter._event_text(value["content"])
        return ""

    @staticmethod
    def _event_content(value: Any) -> list[dict[str, Any]] | str:
        """把 ACP content block 映射为 EvalScope 的消息 content。"""
        if not isinstance(value, list):
            return EvalScopeExporter._event_text(value)
        blocks = []
        for item in value:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "text" and isinstance(item.get("text"), str):
                blocks.append({"type": "text", "text": item["text"]})
            elif item_type == "image" and isinstance(item.get("data"), str):
                blocks.append({"type": "image", "image": item["data"], "detail": "auto"})
            elif item_type == "audio" and isinstance(item.get("data"), str):
                blocks.append({"type": "audio", "audio": item["data"], "format": "mp3"})
            else:
                text = EvalScopeExporter._event_text(item)
                if text:
                    blocks.append({"type": "text", "text": text})
        return blocks or ""

    @staticmethod
    def _native_tool_inputs(rollout: Path) -> dict[str, Any]:
        """从同题目的 OpenCode 数据库补回 ACP 汇总事件缺失的工具参数。"""
        database = rollout / "agent" / "opencode-native.db"
        if not database.is_file():
            return {}
        connection = None
        try:
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
            rows = connection.execute(
                "SELECT data FROM session_message WHERE type = 'assistant'"
            ).fetchall()
        except (OSError, sqlite3.Error, ValueError):
            return {}
        finally:
            if connection is not None:
                connection.close()

        inputs: dict[str, Any] = {}
        for (raw_data,) in rows:
            try:
                message = json.loads(raw_data)
            except (TypeError, ValueError):
                continue
            for part in message.get("content", []):
                if not isinstance(part, dict) or part.get("type") != "tool":
                    continue
                tool_id = part.get("id")
                state = part.get("state") or {}
                value = state.get("input", part.get("input"))
                if tool_id and value is not None:
                    inputs[tool_id] = value
        return inputs

    @staticmethod
    def _transcript(
        events: list[dict[str, Any]],
        tool_inputs: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """将 ACP 事件转换为 EvalScope 的 Messages 和 AgentTrace。"""
        messages: list[dict[str, Any]] = []
        trace_events: list[dict[str, Any]] = []
        step = 0
        for index, event in enumerate(events):
            event_type = event.get("type")
            message_id = f"acp-{index}"
            if event_type == "user_message":
                messages.append({"id": message_id, "role": "user", "content": event.get("text", "")})
                continue
            if event_type in {"agent_thought", "agent_message"}:
                text = event.get("text", "")
                content = [{"type": "reasoning", "reasoning": text}] if event_type == "agent_thought" else text
                messages.append({"id": message_id, "role": "assistant", "content": content})
                trace_events.append({
                    "step": step,
                    "type": "model_generate",
                    "message_id": message_id,
                    "payload": {"kind": event_type},
                })
                step += 1
                continue
            if event_type == "tool_call":
                tool_id = event.get("tool_call_id") or f"acp-tool-{index}"
                name = event.get("title") or event.get("kind") or "tool"
                arguments = event.get("arguments") or event.get("input") or (tool_inputs or {}).get(tool_id) or {}
                if not isinstance(arguments, dict):
                    arguments = {"command": arguments} if name in {"shell", "execute"} else {"value": arguments}
                messages.append({
                    "id": message_id,
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": tool_id,
                        "function": {"name": name, "arguments": arguments},
                    }],
                })
                trace_events.append({
                    "step": step,
                    "type": "tool_call",
                    "message_id": message_id,
                    "payload": {"id": tool_id, "name": name, "arguments": arguments},
                })
                result_id = f"{message_id}-result"
                messages.append({
                    "id": result_id,
                    "role": "tool",
                    "content": EvalScopeExporter._event_content(event.get("content", "")),
                    "tool_call_id": tool_id,
                    "function": name,
                })
                trace_events.append({
                    "step": step,
                    "type": "tool_result",
                    "message_id": result_id,
                    "payload": {"id": tool_id, "status": event.get("status")},
                })
                step += 1
                continue
            if event_type in {"error", "submit", "run_start", "run_end", "env_exec", "nudge"}:
                trace_events.append({
                    "step": step,
                    "type": event_type,
                    "payload": {key: value for key, value in event.items() if key != "type"},
                })
        if not messages and not trace_events:
            return [], None
        return messages, {"framework": "opencode-acp", "strategy": "acp", "max_steps": 0, "events": trace_events}

    def _prompt(self, rollout: Path, events: list[dict[str, Any]]) -> str:
        prompts = self._read_json(rollout / "prompts.json", [])
        if isinstance(prompts, list) and prompts and isinstance(prompts[0], str):
            return prompts[0]
        return next(
            (
                event["text"]
                for event in events
                if event.get("type") == "user_message"
                and isinstance(event.get("text"), str)
            ),
            "",
        )

    def _rows_for(self, rollout: Path, index: int) -> tuple[dict, dict]:
        trajectory = rollout / "trajectory" / "acp_trajectory.jsonl"
        events = self._read_events(trajectory)
        result = self._read_json(rollout / "result.json", {})
        config = self._read_json(rollout / "config.json", {})
        task = result.get("task_name") or rollout.name.split("__", 1)[0]
        model = result.get("model") or config.get("model") or result.get("agent") or "unknown"
        metadata = {
            "source_rollout": rollout.relative_to(self.source).as_posix(),
            "task_name": task,
            "model": model,
            "reward": (result.get("rewards") or {}).get("reward"),
            "execution_status": "completed",
            "verifier_status": "completed",
            "trajectory_path": str(trajectory.relative_to(self.source)),
            "trajectory": events,
            "tool_inputs": self._native_tool_inputs(rollout),
        }
        prompt = self._prompt(rollout, events)
        answer = self._answer(events)
        dataset = {"messages": [{"role": "user", "content": prompt}], "response": answer, "metadata": metadata}
        prediction = {
            "index": index,
            "model": model,
            "model_output": {
                "id": None,
                "model": model,
                "choices": [{"message": {"id": None, "role": "assistant", "content": answer}, "finish_reason": "stop"}],
                "metadata": metadata,
            },
        }
        return dataset, prediction

    @staticmethod
    def _write_jsonl(path: Path, rows: list[dict]) -> None:
        # 原子替换避免前端读到半个文件。
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            temp.write("\n".join(json.dumps(row, ensure_ascii=False) for row in rows))
            if rows:
                temp.write("\n")
            temporary = Path(temp.name)
        os.replace(temporary, path)

    @staticmethod
    def _write_json(path: Path, value: dict) -> None:
        # 报告文件也使用临时文件，EvalScope 扫描时不会读到半个 JSON。
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            json.dump(value, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
            temporary = Path(temp.name)
        os.replace(temporary, path)

    @staticmethod
    def _write_review_html(path: Path, records: list[dict[str, Any]]) -> None:
        """生成一页一条记录的人工审阅表。"""
        rows = []
        for record in records:
            verifier = record.get("verifier") or {}
            task = record.get("task") or {}
            failed = verifier.get("failed_checks") or []
            failed_html = "<br>".join(
                html.escape(str(item.get("name") or item.get("message") or ""))
                for item in failed
            ) or "-"
            rows.append(
                "<tr>"
                f"<td>{html.escape(str(record.get('review_status', '')))}</td>"
                f"<td>{html.escape(str(record.get('task_name', '')))}</td>"
                f"<td>{html.escape(str(record.get('model', '')))}</td>"
                f"<td>{html.escape(str(verifier.get('reward', '')))}</td>"
                f"<td>{html.escape(str(verifier.get('passed', '')))} / {html.escape(str(verifier.get('tests', '')))}</td>"
                f"<td>{failed_html}</td>"
                f"<td>{html.escape(str(record.get('diagnosis', '')))}</td>"
                f"<td>{html.escape(str(task.get('objective', '')))}</td>"
                "</tr>"
            )
        content = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<title>SkillsBench human review</title>"
            "<style>body{font-family:system-ui;margin:1.5rem}table{border-collapse:collapse;width:100%;font-size:13px}"
            "td,th{border:1px solid #ddd;padding:.45rem;vertical-align:top}th{position:sticky;top:0;background:#f5f5f5}"
            "td:nth-child(8){min-width:360px;max-width:640px}</style></head><body>"
            "<h1>SkillsBench human review</h1>"
            "<table><thead><tr><th>Status</th><th>Task</th><th>Model</th><th>Reward</th>"
            "<th>Tests</th><th>Failed checks</th><th>Diagnosis</th><th>Objective</th></tr></thead><tbody>"
            f"{''.join(rows)}</tbody></table></body></html>"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    @staticmethod
    def _model_dir(model: str) -> str:
        # EvalScope 把模型名当作目录名，保留短横线和点即可。
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", model).strip("._") or "unknown"

    def _write_evalscope_reports(
        self,
        runs: list[dict],
        predictions: list[dict],
        datasets: list[dict],
    ) -> None:
        """写入 EvalScope Reports 页面需要的最小目录结构。"""
        experiment_root = self.destination / "skillsbench-live"
        report_root = experiment_root / "reports"
        report_root.mkdir(parents=True, exist_ok=True)
        config_path = experiment_root / "configs" / "task_config.yaml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            "evalscope_version: exported\n"
            "datasets: [skillsbench]\n"
            "model_task: text_generation\n"
            "eval_backend: Native\n"
            "source_format: benchflow_acp\n",
            encoding="utf-8",
        )
        grouped: dict[str, list[dict]] = {}
        for run in runs:
            grouped.setdefault(run["model"], []).append(run)
        prediction_groups = self._group_predictions(predictions)
        dataset_groups = self._group_datasets(datasets)
        active_models = set(grouped) | set(prediction_groups) | set(dataset_groups)
        for model_root in (
            report_root,
            experiment_root / "predictions",
            experiment_root / "reviews",
        ):
            self._remove_stale_model_dirs(model_root, {self._model_dir(model) for model in active_models})

        report_rows = []
        for model, model_runs in grouped.items():
            scores = [item["reward"] for item in model_runs if isinstance(item["reward"], (int, float))]
            score = sum(scores) / len(scores) if scores else 0.0
            model_dir = report_root / self._model_dir(model)
            report = {
                "name": f"{model}@skillsbench",
                "dataset_name": "skillsbench",
                "dataset_pretty_name": "SkillsBench",
                "dataset_description": "BenchFlow ACP 轨迹导出的 SkillsBench 结果。",
                "model_name": model,
                "score": score,
                "metrics": [{
                    "name": "reward",
                    "num": len(model_runs),
                    "score": score,
                    "macro_score": score,
                    "categories": [{
                        "name": ["default"],
                        "num": len(model_runs),
                        "score": score,
                        "macro_score": score,
                        "subsets": [{
                            "name": "all",
                            "score": score,
                            "num": len(model_runs),
                            "is_aggregate": False,
                        }],
                    }],
                }],
                "analysis": "ACP trajectory export",
                "perf_metrics": None,
                "num": len(model_runs),
            }
            self._write_json(model_dir / "skillsbench.json", report)
            report_rows.append({"model": model, "score": score, "count": len(model_runs)})

        # Reports 页面通过这个文件展示单次导出的概览，详情仍读取上面的 JSON。
        rows_html = "".join(
            f"<tr><td>{row['model']}</td><td>{row['score']:.4f}</td><td>{row['count']}</td></tr>"
            for row in report_rows
        )
        html = (
            "<!doctype html><html><head><meta charset='utf-8'><title>SkillsBench</title>"
            "<style>body{font-family:system-ui;margin:2rem}table{border-collapse:collapse}"
            "td,th{border:1px solid #ddd;padding:.5rem}</style></head><body>"
            "<h1>SkillsBench</h1><table><thead><tr><th>Model</th><th>Score</th>"
            f"<th>Samples</th></tr></thead><tbody>{rows_html}</tbody></table></body></html>"
        )
        html_path = self.destination / "skillsbench-live" / "reports" / "report.html"
        html_path.write_text(html, encoding="utf-8")

        # 方便后续查看原始转换结果，预测文件按模型放在同一个 EvalScope 实验目录。
        for model, model_predictions in prediction_groups.items():
            self._write_jsonl(
                self.destination / "skillsbench-live" / "predictions" / self._model_dir(model) / "skillsbench.jsonl",
                model_predictions,
            )

        # EvalScope 的报告详情通过 reviews/<model>/... 读取逐题记录。
        for model, model_datasets in dataset_groups.items():
            reviews = []
            for index, dataset in enumerate(model_datasets, start=1):
                metadata = dataset.get("metadata", {})
                answer = dataset.get("response", "")
                reward = metadata.get("reward")
                score = reward if isinstance(reward, (int, float)) else 0.0
                messages, agent_trace = self._transcript(
                    metadata.get("trajectory", []),
                    metadata.get("tool_inputs", {}),
                )
                sample_metadata = {
                    key: value
                    for key, value in metadata.items()
                    if key not in {"trajectory", "tool_inputs"}
                }
                if not messages:
                    messages = [
                        {"role": "user", "content": dataset.get("messages", [{}])[0].get("content", "")},
                        {"role": "assistant", "content": answer},
                    ]
                reviews.append({
                    "index": index,
                    "target": None,
                    "messages": messages,
                    "agent_trace": agent_trace,
                    "sample_score": {
                        "score": {
                            "value": {"reward": score},
                            "prediction": answer,
                            "extracted_prediction": answer,
                            "main_score_name": "reward",
                        },
                        "sample_metadata": sample_metadata,
                    },
                })
            self._write_jsonl(
                self.destination / "skillsbench-live" / "reviews" / self._model_dir(model) / "skillsbench_all.jsonl",
                reviews,
            )

    @staticmethod
    def _remove_stale_model_dirs(root: Path, active_models: set[str]) -> None:
        """让派生目录跟随当前 source，删除已经不存在的模型目录。"""
        if not root.is_dir():
            return
        for child in root.iterdir():
            if child.is_dir() and child.name not in active_models:
                shutil.rmtree(child, ignore_errors=True)

    @staticmethod
    def _group_predictions(predictions: list[dict]) -> dict[str, list[dict]]:
        grouped: dict[str, list[dict]] = {}
        for prediction in predictions:
            model = prediction.get("model") or "unknown"
            grouped.setdefault(model, []).append(prediction)
        return grouped

    @staticmethod
    def _group_datasets(datasets: list[dict]) -> dict[str, list[dict]]:
        grouped: dict[str, list[dict]] = {}
        for dataset in datasets:
            model = (dataset.get("metadata") or {}).get("model") or "unknown"
            grouped.setdefault(model, []).append(dataset)
        return grouped

    def _rollouts(self) -> list[Path]:
        rollouts = {path.parent.parent for path in self._trajectory_files()}
        for path in self.source.rglob("result.json"):
            relative = path.relative_to(self.source)
            if relative.parts and relative.parts[0] != "archive":
                rollouts.add(path.parent)
        return sorted(rollouts, key=lambda path: path.as_posix())

    def _trajectory_files(self) -> list[Path]:
        """只扫描当前 output，归档结果通过单独 source 查看。"""
        files = []
        for path in self.source.rglob("trajectory/acp_trajectory.jsonl"):
            relative = path.relative_to(self.source)
            if relative.parts and relative.parts[0] == "archive":
                continue
            if path.is_file():
                files.append(path)
        return files

    def _watch_files(self) -> list[Path]:
        """监听结果文件，确保 result.json 晚于轨迹生成时也会刷新报告。"""
        files = set(self._trajectory_files())
        for pattern in ("result.json", "verifier/reward.txt"):
            for path in self.source.rglob(pattern):
                relative = path.relative_to(self.source)
                if relative.parts and relative.parts[0] != "archive":
                    files.add(path)
        return sorted(files, key=lambda path: path.as_posix())

    def export_once(self) -> int:
        datasets, predictions, runs = [], [], []
        excluded = []
        review_records = []
        for rollout in self._rollouts():
            included, reason, identity = self._classify_rollout(rollout)
            review_records.append(self._review_record(rollout, included, reason, identity))
            if not included:
                excluded.append({**identity, "reason": reason})
                continue
            index = len(datasets)
            dataset, prediction = self._rows_for(rollout, index)
            datasets.append(dataset)
            predictions.append(prediction)
            runs.append({key: dataset["metadata"][key] for key in ("task_name", "model", "reward", "source_rollout")})

        self._write_jsonl(self.destination / "dataset.jsonl", datasets)
        self._write_jsonl(self.destination / "predictions.jsonl", predictions)
        self._write_jsonl(self.destination / "excluded_runs.jsonl", excluded)
        self._write_jsonl(self.destination / "human_review.jsonl", review_records)
        self._write_review_html(self.destination / "human_review.html", review_records)
        self._write_evalscope_reports(runs, predictions, datasets)
        exclusion_counts: dict[str, int] = {}
        for item in excluded:
            reason = item["reason"]
            exclusion_counts[reason] = exclusion_counts.get(reason, 0) + 1
        manifest = {
            "format": "evalscope",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": str(self.source.resolve()),
            "count": len(runs),
            "seen_count": len(runs) + len(excluded),
            "included_count": len(runs),
            "excluded_count": len(excluded),
            "exclusion_counts": exclusion_counts,
            "human_review": "human_review.jsonl",
            "human_review_html": "human_review.html",
            "runs": runs,
        }
        self.destination.mkdir(parents=True, exist_ok=True)
        temporary = self.destination / ".manifest.json.tmp"
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self.destination / "manifest.json")
        print(f"exported {len(runs)} rollouts to {self.destination}", flush=True)
        return len(runs)

    def watch(self, interval: float) -> None:
        # BenchFlow 会原子替换轨迹文件，检查修改时间和大小即可。
        previous = None
        while True:
            files = self._watch_files()
            signature = tuple((str(path), path.stat().st_mtime_ns, path.stat().st_size) for path in files if path.is_file())
            if signature != previous:
                self.export_once()
                previous = signature
            time.sleep(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="导出 SkillsBench ACP 轨迹到 EvalScope JSONL")
    parser.add_argument("--source", type=Path, default=Path("output"))
    parser.add_argument("--output", type=Path, default=Path("output/evalscope-live"))
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=float, default=2.0)
    args = parser.parse_args()
    exporter = EvalScopeExporter(args.source, args.output)
    exporter.watch(args.interval) if args.watch else exporter.export_once()


if __name__ == "__main__":
    main()
