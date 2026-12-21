"""Use BenchFlow's native ACP OpenCode agent and native task.md verifiers."""
import asyncio
import json
import os
import sys
from pathlib import Path
from .local_opencode import use_benchflow_binary


async def run(config_path, opencode_path, version):
    from benchflow.agents.providers import PROVIDERS, ProviderConfig
    from benchflow.evaluation import Evaluation, EvaluationConfig, RetryConfig

    config = json.loads(Path(config_path).read_text())
    oc = json.loads(Path(opencode_path).read_text())
    # 使用 BenchFlow CLI 底层的 Evaluation，以便在同一进程注册本地二进制和 provider。
    use_benchflow_binary(version)
    # BenchFlow's Docker task does not add a host-gateway DNS alias, so the gateway is spelled as an address.
    # It is the machine setting network.container_gateway, exported as MACHINE_CONTAINER_GATEWAY by
    # scripts/machine-env.sh, which envscaler/load-model-env.sh sources before any baseline run.
    # 例：BASELINE_MODEL_BASE_URL 是 http://host.docker.internal:8317/v1、网关是 172.18.0.1 时得到 http://172.18.0.1:8317/v1。
    base_url = os.environ["BASELINE_MODEL_BASE_URL"].replace(
        "://host.docker.internal:", f'://{os.environ["MACHINE_CONTAINER_GATEWAY"]}:')
    PROVIDERS["baseline"] = ProviderConfig(name="baseline", base_url=base_url,
        api_protocol="openai-completions", auth_type="api_key", auth_env="BASELINE_MODEL_API_KEY")
    agent_environment = dict(config["agent_env"])
    for key, value in agent_environment.items():
        if value.startswith("${") and value.endswith("}"):
            agent_environment[key] = os.environ[value[2:-1]]
    agent_environment["BASELINE_MODEL_BASE_URL"] = base_url
    agent_environment["OPENCODE_CONFIG_CONTENT"] = json.dumps(oc)
    selected = set(config.get("include", []))
    tasks = [p for p in sorted(Path(config["tasks_dir"]).iterdir()) if (p/"task.md").exists() and (not selected or p.name in selected)]
    if not tasks or selected - {p.name for p in tasks}:
        raise ValueError("Requested SkillsBench task IDs are missing")
    # 每题用自己的官方 Skill 目录。先检查整批目录，避免中途因缺目录停跑。
    with_skill = config["skill_mode"] == "with-skill"
    if with_skill:
        for task in tasks:
            skills = task / "environment/skills"
            if not skills.is_dir():
                raise FileNotFoundError(f"Native skill directory missing: {skills}")
    for task in tasks:
        cfg = EvaluationConfig(
            agent="opencode", model="baseline/solver", environment="docker",
            reasoning_effort=config["reasoning_effort"], agent_env=agent_environment,
            concurrency=1, retry=RetryConfig(max_retries=0),
            skill_mode=config["skill_mode"],
            skills_dir=str(task / "environment/skills") if with_skill else None,
            job_mode="parallel-independent", loop_strategy="single-shot",
        )
        evaluation = Evaluation(tasks_dir=task, jobs_dir=Path(config["jobs_dir"])/task.name, config=cfg)
        # BenchFlow 原生 runner 负责容器、ACP 交互和 task.md 的评分。
        result = await evaluation.run()
        print(json.dumps({"task": task.name, "total": result.total, "passed": result.passed,
                          "failed": result.failed, "errored": result.errored}), flush=True)


if __name__ == "__main__":
    asyncio.run(run(*sys.argv[1:]))
