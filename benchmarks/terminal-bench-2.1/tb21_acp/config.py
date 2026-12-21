"""Read shared model definitions and adapt host URLs for task containers."""
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit

BENCH = Path(__file__).resolve().parents[1]
# Values written as ${...} in config.acp.json are machine settings (container gateway, proxies),
# read by the project's tools/machine_config.py; this module may run in an interpreter whose
# import path does not hold the project root.
PROJECT = BENCH.parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))
from tools.machine_config import expand_all  # noqa: E402


def load_settings(path=None):
    """Keep benchmark paths local while referencing existing shared runtimes.

    Machine settings written as ${...} are expanded first, so callers only see real values.
    """
    settings = expand_all(json.loads(Path(path or BENCH / "config.acp.json").read_text()))
    for key in ("harbor_python", "acp_python", "uv_python", "bun", "uv",
                "opencode_root", "model_config", "docker_bin"):
        settings[key] = os.path.abspath(BENCH / settings[key])
    settings["docker_config"] = os.path.abspath(BENCH / settings["docker_config"])
    if "://" not in settings["docker_host"]:
        settings["docker_host"] = "unix://" + os.path.abspath(BENCH / settings["docker_host"])
    for harness in ("deepseek", "codex"):
        if harness in settings:
            for key in ("root", "node"):
                settings[harness][key] = os.path.abspath(BENCH / settings[harness][key])
    return settings


def model_config(settings):
    """Parse the shared JSONC config with OpenCode's installed JSONC parser."""
    parser = (Path(settings["opencode_root"]) /
              "packages/cli/node_modules/jsonc-parser/lib/esm/main.js")
    program = (
        "import {parse} from " + json.dumps(str(parser)) + ";"
        "const errors=[]; const config=parse(await Bun.file(process.argv[1]).text(),errors,"
        "{allowTrailingComma:true});"
        "if(errors.length) throw new Error('Invalid shared OpenCode JSONC');"
        "console.log(JSON.stringify(config));"
    )
    env = os.environ.copy()
    env["BUN_RUNTIME_TRANSPILER_CACHE_PATH"] = str(BENCH / "cache/bun")
    result = subprocess.run(
        [settings["bun"], "-e", program, settings["model_config"]],
        env=env, check=True, capture_output=True, text=True,
    )
    config = json.loads(result.stdout)
    provider, model = settings["model"].split("/", 1)
    if model not in config.get("providers", {}).get(provider, {}).get("models", {}):
        raise ValueError("Selected model is absent from the shared OpenCode config")
    config["model"] = settings["model"]
    config["autoupdate"] = False
    config["share"] = "disabled"
    # Rewrite loopback hosts in this in-memory copy for container reachability.
    for item in config.get("providers", {}).values():
        options = item.get("settings", {})
        url = options.get("baseURL")
        if not url:
            continue
        parts = urlsplit(url)
        if parts.hostname in ("localhost", "127.0.0.1", "::1"):
            port = ":" + str(parts.port) if parts.port else ""
            options["baseURL"] = urlunsplit(parts._replace(
                netloc=settings["container_host"] + port))
    return config


def download_env(settings, *, container=False):
    """Direct TUNA and local API requests; use the selected proxy elsewhere."""
    no_proxy = ",".join(dict.fromkeys([
        "localhost", "127.0.0.1", "::1", settings["container_host"],
        "host.docker.internal", *settings["direct_download_hosts"],
    ]))
    proxy = settings["download_proxy" if container else "host_download_proxy"]
    env = {
        "NO_PROXY": no_proxy, "no_proxy": no_proxy,
        "PIP_INDEX_URL": settings["pypi_index_url"],
        "PIP_EXTRA_INDEX_URL": "",
        # General packages use TUNA; MTEB pins CPU wheels from the local cache.
        "UV_INDEX_URL": settings["pypi_index_url"],
        "UV_EXTRA_INDEX_URL": "",
        "TB21_BULLSEYE_SNAPSHOT": settings["bullseye_snapshot"],
        "TB21_BULLSEYE_SNAPSHOT_BASE": settings["bullseye_snapshot_base"],
        "TB21_APT_MIRROR": settings["apt_mirror"],
        "TB21_APT_SECURITY_MIRROR": settings["apt_security_mirror"],
        "TB21_UBUNTU_MIRROR": settings["ubuntu_mirror"],
    }
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env[key] = proxy
    for key in ("ALL_PROXY", "all_proxy"):
        env[key] = ""
    return env


def execution_env(settings):
    """Pass one download policy to host-side Docker and preparation commands."""
    env = os.environ.copy()
    env.update(download_env(settings))
    no_proxy = env["NO_PROXY"]
    env.update({
        "NO_PROXY": no_proxy, "no_proxy": no_proxy,
        "DOCKER_HOST": settings["docker_host"], "DOCKER_CONFIG": settings["docker_config"],
        "TB21_DOWNLOAD_PROXY": settings["download_proxy"], "TB21_NO_PROXY": no_proxy,
        "TB21_BENCH_ROOT": str(BENCH),
        "TB21_OPENCODE_ROOT": settings["opencode_root"],
        "TB21_BUN_ROOT": str(Path(settings["bun"]).parent.parent),
        "TB21_ACP_ROOT": str(Path(settings["acp_python"]).parent.parent),
        "TB21_ACP_PYTHON": settings["acp_python"],
        "TB21_PYTHON_ROOT": settings["uv_python"],
        "TB21_UV_VERSION": settings["uv_version"],
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    env["PATH"] = str(Path(settings["docker_bin"]).parent) + ":" + env.get("PATH", "")
    return env


def codex_agent_config(settings, model, *, context_window=131072, reasoning_effort="high", package=False):
    """以 SkillsBench 使用的 Responses 配置启动共享 Codex ACP。"""
    codex = settings["codex"]
    if model != codex["model"]:
        raise ValueError(f"未配置的 Codex 模型 {model}")
    if reasoning_effort not in {"low", "medium", "high", "xhigh"}:
        raise ValueError("reasoning_effort 须为 low、medium、high 或 xhigh")
    if type(context_window) is not int or not 4096 <= context_window <= 1048576:
        raise ValueError("context_window 须为 4096～1048576 的整数")
    provider = "relay"
    config = {
        "model": model,
        "model_reasoning_effort": reasoning_effort,
        "model_context_window": context_window,
        "model_auto_compact_token_limit": 1000000000,
        "model_provider": provider,
        "web_search": "disabled",
        "model_providers": {
            provider: {
                "name": "上游网关",
                "base_url": codex["base_url"],
                "env_key": "OPENAI_API_KEY",
                "wire_api": "responses",
                "supports_websockets": False,
            },
        },
        # 任务容器 MCP 通过 Codex 自身配置注册，随会话工具列表发送给模型。
        "mcp_servers": {
            "terminal-bench": {
                "command": settings["acp_python"],
                "args": ["/opt/tb21/terminal_mcp.py"],
            },
        },
        # 终端工具使用任务环境，模型凭据由提供方客户端读取。
        "shell_environment_policy": {"exclude": ["OPENAI_API_KEY"]},
    }
    env = download_env(settings, container=True)
    env.update({
        "CODEX_CONFIG": json.dumps(config),
        "MODEL_PROVIDER": provider,
        "INITIAL_AGENT_MODE": "agent-full-access",
        "CODEX_HOME": "/tmp/tb21-codex",
        "OPENAI_API_KEY": "$" + "{" + codex["api_key_env"] + "}",
        "DEFAULT_AUTH_REQUEST": json.dumps({
            "methodId": "api-key",
            "_meta": {"api-key": {"apiKey": "$" + "{" + codex["api_key_env"] + "}"}},
        }),
        "TB21_ACP_MESSAGE_LIMIT": str(settings["acp_message_limit"]),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return {
        "import_path": (
            "env_interface.adapters.terminal_bench.codex_acp:PackageCodexACP"
            if package else "tb21_acp.codex_agent:CodexACP"
        ),
        "model_name": model,
        "env": env,
        "extra_allowed_hosts": [urlsplit(codex["base_url"]).hostname],
        "kwargs": {
            "codex_root": codex["root"], "node": "/opt/tb21/node",
            "acp_python": settings["acp_python"], "context_window": context_window,
            "upstream": "/opt/tb21-budget/relay.sock",
        },
    }


def deepseek_agent_config(settings, model, output_tokens, *, package=False):
    """原题与分支共用同一个 Messages 网关和 ACP 启动配置。"""
    deepseek = settings["deepseek"]
    if model not in deepseek["models"]:
        raise ValueError(f"未配置的 DeepSeek 模型 {model}")
    if type(output_tokens) is not int or not 1 <= output_tokens <= 65536:
        raise ValueError("输出 Token 上限须为 1～65536 的整数")
    agent_env = download_env(settings, container=True)
    agent_env.update({
        "DEEPSEEK_BASE_URL": deepseek["base_url"],
        "DEEPSEEK_API_KEY": "${" + settings["api_key_env"] + "}",
        "DSH_MODEL": model,
        "DSH_HOME": "/logs/agent/dsh-home",
        "DSH_PERMISSION_MODE": "danger-full-access",
        "DSH_TELEMETRY_MODE": "DISABLED",
        "TB21_ACP_MESSAGE_LIMIT": str(settings["acp_message_limit"]),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return {
        "import_path": ("task_framework.acp_agent:PackageDeepSeekACP" if package
                        else "tb21_acp.deepseek_agent:DeepSeekACP"),
        "model_name": f"deepseek-official/{model}",
        "env": agent_env,
        "kwargs": {"deepseek_root": deepseek["root"], "node": "/opt/tb21/node",
                   "acp_python": settings["acp_python"], "output_tokens": output_tokens},
    }


def job_config(settings, run, tasks, opencode):
    """Submit whole tasks to Harbor with native budgets and scoring."""
    credential = settings["api_key_env"]
    host_env = execution_env(settings)
    agent_env = download_env(settings, container=True)
    agent_env.update({
        credential: "$" + "{" + credential + "}",
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        "OPENCODE_CONFIG": "/logs/agent/opencode.json",
        "XDG_DATA_HOME": "/logs/agent/opencode/xdg-data",
        "XDG_STATE_HOME": "/logs/agent/opencode/xdg-state",
        "XDG_CACHE_HOME": "/logs/agent/opencode/xdg-cache",
        "BUN_RUNTIME_TRANSPILER_CACHE_PATH": "/logs/agent/opencode/xdg-cache/bun",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENCODE_FAKE_VCS": "git",
        "TB21_ACP_MESSAGE_LIMIT": str(settings["acp_message_limit"]),
    })
    return {
        "job_name": "native", "jobs_dir": str(run),
        "n_attempts": settings["attempts"], "n_concurrent_trials": settings["workers"],
        "retry": {"max_retries": 0},
        "environment": {
            "type": "docker", "delete": True,
            "kwargs": {"extra_docker_compose_paths": [str(BENCH / "compose.acp.yaml")]},
        },
        "agents": [{
            "import_path": "tb21_acp.agent:LocalSourceACP",
            "model_name": settings["model"], "env": agent_env,
            "kwargs": {
                "opencode_config": opencode, "opencode_root": settings["opencode_root"],
                "bun": settings["bun"], "acp_python": settings["acp_python"],
            },
        }],
        "datasets": [{"path": str(BENCH / "datasets/tasks"), "task_names": tasks}],
    }
