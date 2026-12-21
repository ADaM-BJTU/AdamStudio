"""Serve the role-scoped model routes owned by opencode-eval.

The benchmark runners use the route URL from ``envscaler/shared/llm.yaml``.
This process authenticates those local calls and forwards the judge request to
the configured CLIProxy endpoint without reading WorkBuddy's old models.json.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, ProxyHandler, build_opener

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "envscaler" / "shared" / "llm.yaml"
DIRECT = build_opener(ProxyHandler({}))


def load_dotenv(path: Path) -> None:
    """Load project keys without replacing values supplied by the launcher."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def load_settings(path: Path) -> dict:
    """Read the gateway section and keep the model route in one project file."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    gateway = data.get("gateway") or {}
    route = (gateway.get("routes") or {}).get("judge") or {}
    required = ("path", "model", "api_key_env", "upstream_base_url")
    missing = [name for name in required if not route.get(name)]
    if missing:
        raise ValueError(f"gateway.routes.judge is missing: {', '.join(missing)}")
    return {
        "host": str(gateway.get("host", "127.0.0.1")),
        "port": int(gateway.get("port", 18817)),
        "route": route,
    }


def upstream_key(route: dict) -> str:
    """Read the upstream key from an environment variable or provider config."""
    env_name = str(route.get("upstream_api_key_env") or "").strip()
    if env_name:
        value = os.environ.get(env_name, "")
        if value:
            return value
    config_file = str(route.get("upstream_api_key_file") or "").strip()
    if config_file:
        data = yaml.safe_load(Path(config_file).read_text(encoding="utf-8")) or {}
        values = data.get("api-keys") or []
        if values:
            return str(values[0])
    return ""


class GatewayHandler(BaseHTTPRequestHandler):
    """Forward one authenticated role route and preserve the upstream stream."""

    protocol_version = "HTTP/1.1"
    server_version = "OpenCodeEvalGateway/1"

    def log_message(self, *_args) -> None:
        # Request bodies and credentials must never enter the gateway log.
        return

    @property
    def settings(self) -> dict:
        return self.server.settings  # type: ignore[attr-defined]

    def reply_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self) -> None:
        route = self.settings["route"]
        if self.path != "/health":
            self.reply_json(404, {"error": "Unknown route"})
            return
        self.reply_json(200, {
            "status": "ok",
            "route": route["path"],
            "model": route["model"],
            "upstream": route["upstream_base_url"],
            "upstream_key_available": bool(upstream_key(route)),
        })

    def do_POST(self) -> None:
        route = self.settings["route"]
        endpoint = route["path"].rstrip("/") + "/chat/completions"
        if self.path != endpoint:
            self.reply_json(404, {"error": "Unknown model route"})
            return

        expected_key = os.environ.get(str(route["api_key_env"]), "")
        supplied_key = self.headers.get("Authorization", "")
        if not expected_key or not hmac.compare_digest(
            supplied_key, f"Bearer {expected_key}"
        ):
            self.reply_json(401, {"error": "Project gateway authentication required"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            request_body = json.loads(self.rfile.read(length))
            if request_body.get("model") != route["model"]:
                self.reply_json(400, {"error": "Unexpected model for this role"})
                return
            key = upstream_key(route)
            if not key:
                self.reply_json(503, {"error": "Judge upstream key is not configured"})
                return
            target = route["upstream_base_url"].rstrip("/") + "/chat/completions"
            request = Request(
                target,
                data=json.dumps(request_body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                    "Accept": self.headers.get("Accept", "application/json"),
                },
            )
            with DIRECT.open(request, timeout=180) as response:
                self.forward(response)
        except json.JSONDecodeError:
            self.reply_json(400, {"error": "Request body must be JSON"})
        except HTTPError as error:
            error.read()
            self.reply_json(error.code, {"error": f"Judge upstream returned HTTP {error.code}"})
        except (URLError, TimeoutError):
            self.reply_json(502, {"error": "Judge upstream connection failed"})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def forward(self, response) -> None:
        """Stream JSON or SSE bytes while closing the client connection cleanly."""
        self.send_response(response.status)
        content_type = response.headers.get("Content-Type", "application/json")
        self.send_header("Content-Type", content_type)
        content_length = response.headers.get("Content-Length")
        if content_length:
            self.send_header("Content-Length", content_length)
        self.send_header("Connection", "close")
        self.end_headers()
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            self.wfile.write(chunk)
            self.wfile.flush()
        self.close_connection = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    load_dotenv(PROJECT_ROOT / ".env")
    settings = load_settings(args.config)
    with ThreadingHTTPServer((settings["host"], settings["port"]), GatewayHandler) as server:
        server.settings = settings  # type: ignore[attr-defined]
        print(
            f"OpenCode project gateway ready on {settings['host']}:{settings['port']}",
            flush=True,
        )
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

