"""Run the project OpenCode server with a screenshot-only model connection."""
import base64
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from .core import write_json


MODEL_ENV_KEYS = ("MOBILE_MODEL_ID", "MOBILE_MODEL_BASE_URL", "MOBILE_MODEL_API_KEY",
                  "MOBILE_MODEL_REASONING_EFFORT", "MOBILE_MODEL_THINKING",
                  "MOBILE_MODEL_CONTEXT_TOKENS", "MOBILE_MODEL_MAX_OUTPUT_TOKENS")


def model_profile():
    return {"model_id": os.environ["MOBILE_MODEL_ID"],
            "reasoning_effort": os.environ["MOBILE_MODEL_REASONING_EFFORT"],
            "thinking": os.environ["MOBILE_MODEL_THINKING"],
            "context_tokens": int(os.environ["MOBILE_MODEL_CONTEXT_TOKENS"]),
            "max_output_tokens_per_step": int(os.environ["MOBILE_MODEL_MAX_OUTPUT_TOKENS"])}


def request(base, path, payload=None, method=None, timeout=300, *, authorization):
    body = None if payload is None else json.dumps(payload).encode()
    req = Request(base + path, body, {
        "Content-Type": "application/json", "Authorization": authorization,
    }, method=method)
    with build_opener(ProxyHandler({})).open(req, timeout=timeout) as response:
        if response.status == 204:
            return None
        return json.load(response)


def stop_process(process):
    # The run owns this process. Allow a short shutdown before reaping it.
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def provider_handler(profile):
    upstream = os.environ["MOBILE_MODEL_BASE_URL"].rstrip("/")
    key = os.environ["MOBILE_MODEL_API_KEY"]
    limit = profile["max_output_tokens_per_step"]
    proxy = os.environ.get("MOBILE_MODEL_HTTPS_PROXY")
    opener = build_opener(ProxyHandler({"https": proxy, "http": proxy} if proxy else {}))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            # Keep provider parameters and credentials out of OpenCode configs and logs.
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body.update(model=profile["model_id"], reasoning_effort=profile["reasoning_effort"],
                        thinking={"type": profile["thinking"]})
            body["max_tokens"] = min(body.get("max_tokens") or limit, limit)
            if body.get("stream"):
                body["stream_options"] = {"include_usage": True}
            req = Request(upstream + "/chat/completions", json.dumps(body).encode(), {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key,
            })
            try:
                response = opener.open(req, timeout=180)
            except HTTPError as error:
                self.send_error(error.code, "Mobile model API returned HTTP " + str(error.code))
                return
            except (OSError, URLError):
                self.send_error(502, "Mobile model API connection failed")
                return
            with response:
                self.send_response(200)
                self.send_header("Content-Type", response.headers["Content-Type"])
                self.send_header("Connection", "close")
                self.end_headers()
                with suppress(BrokenPipeError, ConnectionResetError):
                    if body.get("stream"):
                        for line in response:
                            self.wfile.write(line)
                    else:
                        self.wfile.write(response.read())

    return Handler


@contextmanager
def opencode(root, run, profile, *, cache_dir):
    model_id = profile["model_id"]
    state = run / "opencode"
    state.mkdir()
    # Share the project-local package cache and keep per-run session state isolated.
    config = state / "opencode.json"
    with ThreadingHTTPServer(("127.0.0.1", 0), provider_handler(profile)) as relay:
        thread = threading.Thread(target=relay.serve_forever, daemon=True)
        thread.start()
        write_json(config, {
            "share": "disabled",
            "permission": {"*": "deny"},
            "enabled_providers": ["mobile"],
            "model": "mobile/" + model_id,
            "provider": {"mobile": {
                "npm": "@ai-sdk/openai-compatible",
                "options": {"baseURL": f"http://127.0.0.1:{relay.server_port}/v1", "apiKey": "local"},
                "models": {model_id: {"name": model_id, "attachment": True, "tool_call": False,
                    "modalities": {"input": ["text", "image"], "output": ["text"]},
                    "limit": {"context": profile["context_tokens"], "output": profile["max_output_tokens_per_step"]}}},
            }},
        })
        # The v2 HTTP server uses Basic auth even on loopback. Each run gets its own password.
        password = secrets.token_urlsafe(32)
        authorization = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()
        env = os.environ | {
            "OPENCODE_CONFIG": str(config),
            "OPENCODE_PASSWORD": password,
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "XDG_CONFIG_HOME": str(state / "config"),
            "XDG_DATA_HOME": str(state / "data"),
            "XDG_STATE_HOME": str(state / "state"),
            "XDG_CACHE_HOME": str(cache_dir),
        }
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        try:
            with (state / "server.log").open("w") as log, subprocess.Popen(
                [str(root / "runtime/opencode/opencode"), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                cwd=state, env=env, stdout=log, stderr=subprocess.STDOUT,
            ) as process:
                try:
                    for _ in range(120):
                        if process.poll() is not None:
                            raise RuntimeError("OpenCode server stopped. See opencode/server.log")
                        try:
                            request(base, "/api/info", timeout=1, authorization=authorization)
                            break
                        except HTTPError as error:
                            # V2 listens before its database and runtime complete startup.
                            if error.code != 503:
                                raise
                        except (OSError, URLError):
                            pass
                        time.sleep(0.25)
                    else:
                        raise RuntimeError("OpenCode server did not become ready")
                    yield OpenCodeVision(base, authorization, run / "model-usage.jsonl", profile)
                finally:
                    stop_process(process)
        finally:
            relay.shutdown()
            thread.join()


class OpenCodeVision:
    """Send an image to OpenCode and associate provider usage with the native task step."""
    def __init__(self, base, authorization, usage_path, profile):
        self.base = base
        self.authorization = authorization
        self.usage_path = usage_path
        self.model_id = profile["model_id"]
        self.reasoning_effort = profile["reasoning_effort"]

    def request(self, path, payload=None, method=None):
        return request(self.base, path, payload, method, authorization=self.authorization)

    def act(self, prompt, image, task, step):
        # V2 admits the prompt first, then exposes the assistant response after the session goes idle.
        session = self.request("/api/session", {
            "title": f"{task} step {step}",
            "model": {"providerID": "mobile", "id": self.model_id},
            "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        })["data"]["id"]
        path = f"/api/session/{session}"
        self.request(path + "/prompt", {"text": prompt, "files": [{"uri": image, "name": "screen"}]})
        self.request(f"/api/experimental/session/{session}/wait", method="POST")
        messages = self.request(path + "/message?order=asc")["data"]
        assistants = [item for item in messages if item["type"] == "assistant"]
        usage = [item["tokens"] for item in assistants if "tokens" in item]
        tokens = None
        if usage:
            tokens = {key: sum(item[key] for item in usage) for key in ("input", "output", "reasoning")}
            tokens["cache"] = {key: sum(item["cache"][key] for item in usage) for key in ("read", "write")}
        failed = not assistants or any(
            item.get("error") or (item["type"] == "idle" and item["outcome"] != "succeeded")
            for item in messages
        )
        with self.usage_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"task_id": task, "step": step, "model": self.model_id,
                                  "reasoning_effort": self.reasoning_effort, "tokens": tokens,
                                  "error": failed}) + "\n")
        if failed:
            raise RuntimeError("OpenCode model call failed. See its session and server log")
        return "\n".join(part["text"] for reply in assistants for part in reply["content"]
                         if part["type"] == "text")
