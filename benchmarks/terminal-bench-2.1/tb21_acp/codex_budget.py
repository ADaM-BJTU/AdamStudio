"""校验 Codex Responses 请求的上下文预算，再流式转发到 上游网关。"""
import argparse
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import socket
from http.client import HTTPConnection, HTTPException
from threading import Thread
from time import monotonic, sleep, time
from urllib.error import HTTPError


COUNT_DELAYS = (2, 5, 10)
COUNT_ATTEMPT_TIMEOUT = 10
COUNT_TOTAL_TIMEOUT = 90
COUNT_RETRY_STATUSES = {502, 503, 504}


def retry_delay(value, default):
    """按网关给出的秒数或 HTTP 日期等待。"""
    if not value:
        return default
    if value.isascii() and value.isdecimal():
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time())
    except (TypeError, ValueError, OverflowError):
        return default


def count_input_tokens(upstream, payload, audit):
    """在当前生成请求内重试计数，返回有效计数或最后的错误状态。"""
    deadline = monotonic() + COUNT_TOTAL_TIMEOUT
    attempts = 0
    status = None
    for default_delay in (*COUNT_DELAYS, None):
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        attempts += 1
        retry_after = None
        status = None
        try:
            with upstream("/responses/input_tokens", payload,
                          timeout=min(COUNT_ATTEMPT_TIMEOUT, remaining)) as response:
                data = json.load(response)
            tokens = data.get("input_tokens") if isinstance(data, dict) else None
            if type(tokens) is not int or tokens <= 0:
                raise ValueError("invalid token count")
        except HTTPError as error:
            status = error.code
            retry_after = error.headers.get("Retry-After")
            error_type = type(error).__name__
        except (OSError, HTTPException, ValueError) as error:
            error_type = type(error).__name__
        else:
            audit(event="count_succeeded", attempts=attempts, recovered=attempts > 1)
            return tokens, None

        audit(event="count_error", attempt=attempts, status=status, error_type=error_type)
        if status is not None and status not in COUNT_RETRY_STATUSES:
            audit(event="count_rejected", attempts=attempts, status=status)
            return None, status
        if default_delay is None:
            break
        delay = retry_delay(retry_after, default_delay)
        if delay >= deadline - monotonic():
            break
        audit(event="count_retry", attempt=attempts, status=status, delay_sec=delay)
        sleep(delay)
    audit(event="count_unavailable", attempts=attempts, status=status)
    return None, 503


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--window", type=int, required=True)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--output-tokens", type=int)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    reserve = args.output_tokens or 32768  # 兼容旧版独立批处理启动脚本。

    class UnixHTTP(HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(self.timeout)
            self.sock.connect(args.upstream)

    journal = Path("/logs/agent/codex-context.jsonl")
    token_fields = {
        "model", "input", "instructions", "tools", "tool_choice",
        "parallel_tool_calls", "reasoning", "text",
    }

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def audit(self, **event):
            with journal.open("a") as stream:
                stream.write(json.dumps(event) + chr(10))

        def fail(self, status, code, message):
            error_type = "server_error" if status >= 500 else "invalid_request_error"
            body = json.dumps({"error": {"type": error_type,
                                        "code": code, "message": message}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def upstream(self, path, body, *, timeout=120):
            # 只转发 API 所需头部，容器内的工具不会读到模型凭据。
            headers = {key: self.headers[key] for key in
                       ("Accept", "User-Agent", "OpenAI-Beta", "Originator")
                       if key in self.headers}
            headers.update({"Content-Type": "application/json",
                            "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
            connection = UnixHTTP("localhost", timeout=timeout)
            try:
                connection.request("POST", path, body=json.dumps(body).encode(), headers=headers)
                response = connection.getresponse()
            except (OSError, HTTPException):
                connection.close()
                raise
            if response.status >= 400 and path == "/responses/input_tokens":
                with response:
                    raise HTTPError(path, response.status, response.reason, response.headers, None)
            return response

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            items = body.get("input") or []
            if (self.path != "/v1/responses" or body.get("context_management") or
                    any(isinstance(item, dict) and item.get("type") == "compaction"
                        for item in items)):
                self.audit(event="compaction_blocked", path=self.path)
                return self.fail(400, "compaction_disabled", "Benchmark compaction is disabled.")
            if body.get("previous_response_id") or body.get("conversation"):
                self.audit(event="count_error", reason="server_side_history")
                return self.fail(400, "context_count_failed", "Full input history is required.")
            counted = {key: value for key, value in body.items() if key in token_fields}
            tokens, count_error = count_input_tokens(self.upstream, counted, self.audit)
            if count_error is not None:
                if count_error == 503:
                    return self.fail(503, "context_count_unavailable", "Input token count temporarily unavailable.")
                return self.fail(count_error, "context_count_failed", "Input token count request rejected.")
            output = body.get("max_output_tokens") or reserve
            if args.output_tokens is not None:
                output = min(output, reserve)
            blocked = tokens + output > args.window
            tool_names = [
                item.get("name") or item.get("type")
                for item in body.get("tools", []) if isinstance(item, dict)
            ]
            input_types = [
                item.get("type", "unknown")
                for item in items if isinstance(item, dict)
            ]
            reasoning = body.get("reasoning")
            additional_tools = [
                item for item in items
                if isinstance(item, dict) and item.get("type") == "additional_tools"
            ]
            additional_names = []
            additional_counts = []
            additional_keys = []
            additional_tool_shapes = []
            for item in additional_tools:
                additional_keys.append(sorted(item))
                nested = item.get("tools")
                if not isinstance(nested, list):
                    nested = item.get("additional_tools")
                if isinstance(nested, list):
                    additional_counts.append(len(nested))
                    for value in nested:
                        if not isinstance(value, dict):
                            continue
                        additional_names.append(value.get("name") or value.get("type"))
                        schema = value.get("parameters") or value.get("input_schema") or value.get("inputSchema") or {}
                        inner_tools = value.get("tools")
                        additional_tool_shapes.append({
                            "name": value.get("name"),
                            "keys": sorted(value),
                            "nested_tool_count": len(inner_tools) if isinstance(inner_tools, list) else 0,
                            "nested_tool_shapes": [
                                {
                                    "name": nested_tool.get("name"),
                                    "type": nested_tool.get("type"),
                                    "keys": sorted(nested_tool),
                                    "schema_keys": sorted((nested_tool.get("parameters") or {}).keys())
                                        if isinstance(nested_tool.get("parameters"), dict) else [],
                                }
                                for nested_tool in inner_tools if isinstance(nested_tool, dict)
                            ] if isinstance(inner_tools, list) else [],
                            "schema_type": schema.get("type") if isinstance(schema, dict) else None,
                            "schema_properties": sorted((schema.get("properties") or {}).keys())
                                if isinstance(schema, dict) else [],
                            "required_count": len(schema.get("required", []))
                                if isinstance(schema, dict) else 0,
                        })
            self.audit(
                event="blocked" if blocked else "forwarded",
                input_tokens=tokens, output_budget=output, context_window=args.window,
                request_keys=sorted(body), input_item_types=input_types,
                tools_present=isinstance(body.get("tools"), list),
                tool_count=len(tool_names), tools=tool_names,
                additional_tools_count=len(additional_tools),
                additional_tools_keys=additional_keys,
                additional_tools_nested_counts=additional_counts,
                additional_tool_names=additional_names,
                additional_tool_shapes=additional_tool_shapes,
                tool_choice=body.get("tool_choice"), model=body.get("model"),
                reasoning_effort=reasoning.get("effort")
                    if isinstance(reasoning, dict) else None,
            )
            if blocked:
                return self.fail(400, "benchmark_context_limit",
                                 "The benchmark context budget was reached.")
            # 约束本次生成长度，保证输入与输出共用同一个预算。
            body["max_output_tokens"] = output
            try:
                response = self.upstream("/responses", body)
            except HTTPError as exc:
                self.audit(event="upstream_error", status=exc.code)
                response = exc
            except OSError as exc:
                self.audit(event="upstream_error", error_type=type(exc).__name__)
                return self.fail(502, "gateway_error", "上游网关 request failed.")
            with response:
                content_type = response.headers.get("Content-Type", "application/json")
                self.audit(event="response_status", status=response.code,
                           content_type=content_type,
                           request_id=response.headers.get("x-request-id"),
                           retry_after=response.headers.get("retry-after"))
                self.send_response(response.code)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                try:
                    if "text/event-stream" in content_type:
                        while line := response.readline():
                            if line.startswith(b"data:"):
                                payload = line[5:].strip()
                                if payload and payload != b"[DONE]":
                                    try:
                                        event = json.loads(payload)
                                    except ValueError:
                                        event = {}
                                    kind = event.get("type")
                                    if kind == "response.output_item.added":
                                        item = event.get("item") or {}
                                        self.audit(event="response_item", item_type=item.get("type"),
                                                   tool_name=item.get("name"))
                                    elif kind in ("response.completed", "error"):
                                        result = event.get("response") or event
                                        usage = result.get("usage") or {}
                                        self.audit(event="response_end", response_type=kind,
                                                   status=result.get("status"),
                                                   usage=usage if kind == "response.completed" else None)
                            self.wfile.write(line)
                            self.wfile.flush()
                    else:
                        body = response.read()
                        try:
                            result = json.loads(body)
                            for item in result.get("output", []):
                                self.audit(event="response_item", item_type=item.get("type"),
                                           tool_name=item.get("name"))
                        except ValueError:
                            pass
                        self.wfile.write(body)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as relay:
        thread = Thread(target=relay.serve_forever, daemon=True)
        thread.start()
        env = os.environ.copy()
        config = json.loads(env["CODEX_CONFIG"])
        config["model_context_window"] = args.window
        # 保持本地阈值在整个实验预算以上，转发器也拒绝压缩请求。
        config["model_auto_compact_token_limit"] = 1000000000
        provider = config["model_provider"]
        config["model_providers"][provider]["base_url"] = (
            f"http://127.0.0.1:{relay.server_port}/v1")
        env["CODEX_CONFIG"] = json.dumps(config)
        return subprocess.call(args.command[1:], env=env)


if __name__ == "__main__":
    raise SystemExit(main())
