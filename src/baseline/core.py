"""Shared paths and model configuration, with no benchmark scoring logic."""
import json
import os
import re
import re
from pathlib import Path
from urllib.parse import urlsplit


def read_json(path):
    # Some native result writers emit NaN or Infinity for unknown model cost.
    text = Path(path).read_text(encoding="utf-8")
    # Harbor may redact numeric configuration values as bare [REDACTED] tokens.
    text = re.sub(r'([:\[,]\s*)\[REDACTED\](?=\s*[,}\]])', r'\1null', text)
    return json.loads(text, parse_constant=lambda _: None)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Suite:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.benchmarks = read_json(self.root / "configs/benchmarks.json")
        self.sources = read_json(self.root / "configs/sources.lock.json")
        local = self.root / "site.local.json"
        self.site = read_json(local) if local.exists() else {}

    @property
    def model(self):
        # Plans include model identity and budgets. Credentials stay in the environment.
        env = os.environ
        return {
            "opencode_version": self.sources["runtimes"]["opencode"],
            "model_id": env["BASELINE_MODEL_ID"],
            "variant": env["BASELINE_MODEL_REASONING_EFFORT"],
            "max_output_tokens": int(env["BASELINE_MODEL_MAX_OUTPUT_TOKENS"]),
            "context_tokens": int(env["BASELINE_MODEL_CONTEXT_TOKENS"]),
            "base_url_env": "BASELINE_MODEL_BASE_URL",
            "api_key_env": "BASELINE_MODEL_API_KEY",
            "attempts": int(env["BASELINE_ATTEMPTS"]),
            "workers": int(env["BASELINE_WORKERS"]),
        }

    @property
    def jobbench_judge(self):
        return {
            "model": os.environ["JUDGE_MODEL"],
            "reasoning_effort": os.environ["JUDGE_REASONING_EFFORT"],
            "api_base": os.environ["JUDGE_API_BASE"],
        }

    @property
    def workbuddy(self):
        return self.root / self.site.get("workbuddy_root", "benchmarks/workbuddy")

    def output_dir(self, name):
        # WorkBuddy 的三套任务共用原生包，各自保存运行结果。
        spec = self.benchmarks[name]
        if spec["runner"] == "workbuddy":
            return self.workbuddy / "output" / spec["subset"]
        return self.root / "benchmarks" / spec.get("entry", name) / "output"

    def source_root(self, name):
        return self.root / self.benchmarks[name]["source_dir"]

    def python(self, name):
        folder = "Scripts" if os.name == "nt" else "bin"
        env_dir = ".venvs/control" if name == "control" else self.benchmarks[name]["runtime_dir"]
        return self.root / env_dir / folder / ("python.exe" if os.name == "nt" else "python")

    def task_root(self, name):
        spec = self.benchmarks[name]
        if spec.get("generated"):
            return self.root / spec["task_dir"]
        if spec["runner"] == "workbuddy":
            return self.workbuddy / "datasets" / f"wb-bench-{spec['subset']}-v1.0/tasks"
        return self.source_root(name) / spec["task_subdir"]

    def env(self):
        env = os.environ.copy()
        # Environment values are inherited at execution and never saved in plans.
        if self.site.get("docker_bin_dir"):
            env["PATH"] = str(self.root / self.site["docker_bin_dir"]) + os.pathsep + env.get("PATH", "")
        if self.site.get("docker_socket"):
            env["DOCKER_HOST"] = "unix://" + str(self.root / self.site["docker_socket"])
        if self.site.get("docker_config"):
            env["DOCKER_CONFIG"] = str(self.root / self.site["docker_config"])
        env["PYTHONPATH"] = str(self.root / "src")
        env["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
        env["JOBBENCH_SKIP_HF_CHECK"] = "1"
        return env


def opencode_config(model):
    # OpenCode resolves env placeholders inside the agent container.
    return {
        "autoupdate": False, "share": "disabled",
        "provider": {"baseline": {
            "npm": "@ai-sdk/openai-compatible", "name": "Baseline model gateway",
            "options": {"baseURL": "{env:" + model["base_url_env"] + "}",
                        "apiKey": "{env:" + model["api_key_env"] + "}"},
            "models": {"solver": {
                "id": model["model_id"], "name": model["model_id"],
                "tool_call": True, "reasoning": True,
                "limit": {"context": model["context_tokens"], "output": model["max_output_tokens"]},
                "variants": {model["variant"]: {"reasoningEffort": model["variant"]}},
            }},
        }},
    }


def agent_env(model):
    env = {
        model["base_url_env"]: "${" + model["base_url_env"] + "}",
        model["api_key_env"]: "${" + model["api_key_env"] + "}",
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        "OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX": str(model["max_output_tokens"]),
    }
    # Pass the selected model proxy into the isolated agent container.
    if proxy := os.environ.get("BASELINE_MODEL_HTTPS_PROXY"):
        env.update(HTTPS_PROXY=proxy, HTTP_PROXY=proxy, https_proxy=proxy, http_proxy=proxy)
    return env


def harbor_config(suite, name, run, tasks=None):
    m = suite.model
    # Native network-restricted tasks still need access to the configured model endpoint.
    model_host=urlsplit(os.environ.get(m['base_url_env'],'')).hostname
    allowed_hosts = [model_host] if model_host else []
    config = {
        "job_name": "native", "jobs_dir": str(run),
        "n_attempts": m["attempts"], "n_concurrent_trials": m["workers"],
        "retry": {"max_retries": 0},
        "environment": {"type": "docker", "delete": True,
                        "kwargs": {"extra_docker_compose_paths": [str(suite.root/"configs/docker-host.yaml")]}},
        "agents": [{"import_path": "baseline.harbor_opencode:LocalOpenCode",
                    "model_name": "baseline/solver", "env": agent_env(m),
                    "extra_allowed_hosts": allowed_hosts,
                    "kwargs": {"version": m["opencode_version"], "variant": m["variant"],
                               "opencode_config": opencode_config(m)}}],
    }
    spec = suite.benchmarks[name]
    if name == "jobbench":
        # Harbor injects Judge settings into the separate verifier environment.
        judge = suite.jobbench_judge
        config["verifier"] = {"env": {
            "JUDGE_MODEL": judge["model"],
            "JUDGE_API_BASE": judge["api_base"],
            "JUDGE_API_KEY": "${JUDGE_API_KEY}",
        }}
    else:
        dataset = {"path": str(suite.task_root(name))}
        if tasks:
            dataset["task_names"] = tasks
        config["datasets"] = [dataset]
    if spec.get("generated"):
        # Harbor 收集交付物或代码。GDPval 使用外部评分，LCB 在独立的评分环境运行隐藏测试。
        config["verifier"] = {"disable": True}
        config["artifacts"] = [{"source": "/workspace/output", "destination": "submission"}]
    return config


def task_ids(suite, name, split=None):
    spec = suite.benchmarks[name]
    if spec["runner"] == "mobile":
        from .mobile import task_ids as mobile_tasks
        return mobile_tasks(suite, name, split)
    marker = "task.md" if spec["runner"] == "benchflow" else "task.toml"
    root = suite.task_root(name)
    if spec["runner"] == "workbuddy":
        job = read_json(suite.workbuddy / "configs/jobs" / f"{spec['subset']}.yaml")
        return job["task_selection"]["names"]
    names = sorted(p.parent.name for p in root.glob(f"*/{marker}"))
    if name == "jobbench":
        names = [value for value in names if value.startswith(spec["split"] + "--")]
    return names
