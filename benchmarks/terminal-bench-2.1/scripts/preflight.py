#!/usr/bin/env python3
"""Check host and container download routes before Terminal-Bench execution."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tb21_acp.config import BENCH, download_env, execution_env, load_settings


def probe(url, proxy=""):
    """Print the selected route and HTTP response; registries use auth 401."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(
        {"http": proxy, "https": proxy} if proxy else {}))
    try:
        with opener.open(url, timeout=20) as response:
            response.read(128)
            code = response.status
    except urllib.error.HTTPError as error:
        if error.code != 401 or not url.endswith("/v2/"):
            raise
        code = error.code
    print(json.dumps({"url": url, "route": proxy or "server-direct", "http": code}), flush=True)


# Execute real package installations in a short-lived probe container.
CONTAINER_CHECK = r'''
import json,os,subprocess,urllib.request
def run(command):
    print("check=" + " ".join(command), flush=True)
    subprocess.run(command, check=True, timeout=180)
run(["sh", "/opt/tb21/scripts/setup-container-sources.sh"])
for url in (os.environ["PIP_INDEX_URL"] + "/pytest/",
            os.environ["TB21_APT_MIRROR"] + "/dists/bookworm/Release"):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=20) as r:
        r.read(128)
        print(json.dumps({"container_direct": url, "http": r.status}), flush=True)
run(["apt-get", "-o", "Acquire::Retries=1", "-o", "Acquire::https::Timeout=25", "update"])
run(["python", "-m", "pip", "download", "--no-deps", "--dest", "/tmp/tb21-pip",
     "pytest==8.4.1"])
run(["uv", "pip", "install", "--python", "/usr/local/bin/python",
     "--target", "/tmp/tb21-uv", "--index-url", os.environ["PIP_INDEX_URL"],
     "pytest==8.4.1", "pytest-json-ctrf==0.3.5"])
run([os.environ["TB21_ACP_PYTHON"], "-c", "import acp; print('mounted ACP SDK ready')"])
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloads-only", action="store_true", help="Skip model requests")
    parser.add_argument("--pull-check", action="store_true", help="Also verify a real Docker pull")
    args = parser.parse_args()
    settings = load_settings()
    docker, env = settings["docker_bin"], execution_env(settings)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    output = BENCH / "output" / ("download-validation-" + stamp)
    output.mkdir(parents=True)
    (output / "download-settings.json").write_text(json.dumps({
        "host": download_env(settings), "container": download_env(settings, container=True),
    }, indent=2) + "\n")
    print("validation:", output, flush=True)
    subprocess.run([docker, "info", "--format", "Docker Engine: {{.ServerVersion}}"],
                   env=env, check=True)
    for url in (settings["pypi_index_url"] + "/pytest/",
                settings["apt_mirror"] + "/dists/bookworm/Release",
                settings["apt_security_mirror"] + "/dists/bookworm-security/Release"):
        probe(url)
    probe("https://registry-1.docker.io/v2/", settings["host_download_proxy"])
    probe(settings["uv_index_url"] + "/torch/", settings["host_download_proxy"])
    image = "python:3.12-slim-bookworm"
    if args.pull_check:
        with (output / "docker-pull.log").open("w") as log:
            result = subprocess.run([docker, "pull", image], env=env, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=240)
        if result.returncode:
            raise SystemExit("Docker pull failed: " + str(output / "docker-pull.log"))
        print("Docker pull passed:", image, flush=True)
    command = [docker, "run", "--rm", "--pull", "never"]
    for key, value in download_env(settings, container=True).items():
        command += ["-e", key + "=" + value]
    command += [
        "-e", "TB21_ACP_PYTHON=" + settings["acp_python"],
        "-e", "UV_CACHE_DIR=/opt/tb21-cache/uv-validation",
        "-v", str(BENCH / "scripts") + ":/opt/tb21/scripts:ro",
        "-v", str(BENCH / "runtime") + ":" + str(BENCH / "runtime") + ":ro",
        "-v", str(BENCH / "cache") + ":/opt/tb21-cache",
        "-v", settings["uv"] + ":/usr/local/bin/uv:ro",
        image, "python", "-u", "-c", CONTAINER_CHECK,
    ]
    print("Checking container apt, pip, uv and mounted ACP runtime...", flush=True)
    with (output / "container-download.log").open("w") as log:
        result = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=600)
    if result.returncode:
        raise SystemExit("Container checks failed: " + str(output / "container-download.log"))
    print("Container download checks passed", flush=True)
    if not args.downloads_only:
        tasks = BENCH / "datasets/tasks"
        # 探测与 DeepSeek Harness 相同的 Messages 接口。
        deepseek = settings["deepseek"]
        endpoint = deepseek["base_url"].replace(settings["container_host"], "127.0.0.1")
        body = json.dumps({"model": deepseek["models"][0],
                           "messages": [{"role": "user", "content": "Reply OK"}],
                           "max_tokens": 128}).encode()
        key = env.get("TB21_API_KEY") or env[settings["api_key_env"]]
        request = urllib.request.Request(endpoint.rstrip("/") + "/v1/messages", data=body,
            headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                     "Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=45) as r:
            print("DeepSeek Messages API: HTTP", r.status, flush=True)
        print("Dataset:", tasks, "free GiB:", shutil.disk_usage(BENCH).free // 1024**3)
        largest = max((int(tomllib.loads(p.read_text()).get("environment", {}).get("storage_mb", 0))
                       for p in tasks.glob("*/task.toml")), default=0)
        budget = largest * settings["workers"] * 1024**2
        if shutil.disk_usage(BENCH).free < budget:
            raise SystemExit("Available disk space is below the concurrent task storage budget")
    (output / "result.json").write_text(json.dumps({"status": "passed", "docker_pull": args.pull_check,
        "container_checks": ["apt-update", "pip-download", "uv-install", "acp-import"]}, indent=2) + "\n")
    print("Preflight passed:", output, flush=True)


if __name__ == "__main__":
    main()
