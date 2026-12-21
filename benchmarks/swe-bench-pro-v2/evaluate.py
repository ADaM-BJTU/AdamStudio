"""先在离线题目容器中解题，再交给官方 PatchReplayAgent 在新容器里评分。"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from aiohttp import ClientSession, ClientTimeout, web
from harbor.job import Job
from harbor.models.job.config import JobConfig

from baseline.core import Suite, read_json
from baseline.swepro import model_config

ROOT = Path(__file__).resolve().parents[2]


async def generate(config, agent):
    # 宿主机代发模型请求。题目容器只看见本次任务的回环地址和占位 key。
    profile = model_config(Suite(ROOT), agent)
    key = os.environ[profile["api_key_env"]]
    base = profile["base_url"].rstrip("/")
    routes = {
        "codex": ["responses", "responses/input_tokens", "responses/compact"],
        "deepseek": ["messages", "messages/count_tokens"],
        "opencode": ["chat/completions"],
    }[agent]

    async def forward(request):
        headers = {k: request.headers[k] for k in (
            "Accept", "Content-Type", "User-Agent", "Anthropic-Version", "Anthropic-Beta",
            "OpenAI-Beta", "Originator", "Session_id",
        ) if k in request.headers}
        headers["Authorization"] = "Bearer " + key
        if agent == "deepseek":
            headers["x-api-key"] = key
        async with client.post(base + request.path.removeprefix("/v1"), headers=headers,
                               params=request.query, data=await request.read()) as response:
            stream = web.StreamResponse(status=response.status, headers={
                "Content-Type": response.headers.get("Content-Type", "application/json")})
            await stream.prepare(request)
            async for chunk in response.content.iter_any():
                await stream.write(chunk)
            return stream

    app = web.Application(client_max_size=64 * 1024 * 1024)
    for route in routes:
        app.router.add_post("/v1/" + route, forward)
    # Unix socket 放在引擎可见的项目目录，转发服务随本次 Harbor 作业结束。
    runner = web.AppRunner(app, access_log=None)
    async with ClientSession(trust_env=True, timeout=ClientTimeout(total=600)) as client:
        with TemporaryDirectory(dir=ROOT / "cache") as tmp:
            sock = str(Path(tmp) / "api.sock")
            os.environ["SWE_MODEL_SOCKET"] = sock
            await runner.setup()
            try:
                await web.UnixSite(runner, sock).start()
                job = await Job.create(config)
                await job.run()
            finally:
                await runner.cleanup()


def prepare_replay_config(config: dict) -> dict:
    """为非 instance_* 命名或 task_name 与目录名不一致的分支试次搭一层回放来源目录。

    上游只读的 PatchReplayAgent 只扫描 source_job/instance_*/result.json，且按 task_name 末尾一段匹配分支目录名。
    原题（hard51）的试次天然满足该条件，原样跳过；分支试次的目录名是 <分支号>__<后缀> 且 task_name 是题号，
    这里在 replay-source/instance_<原试次目录名>/ 下写匹配的 result.json 并复制 model.patch，不改上游工具。
    例：generate/flipt-e2bd19d-studio-original__S5HexqQ 被桥接到
      replay-source/instance_flipt-e2bd19d-studio-original__S5HexqQ，task_name 记为 flipt-e2bd19d-studio-original。
    """
    updated = json.loads(json.dumps(config))
    for agent in updated.get("agents") or []:
        kwargs = agent.get("kwargs") or {}
        source_str = kwargs.get("source_job")
        if not source_str:
            continue
        source_job = Path(source_str)
        if not source_job.is_dir():
            continue
        trials = sorted(p.parent for p in source_job.glob("*/result.json"))
        needs_bridge = False
        entries: list[tuple[Path, str]] = []
        for trial in trials:
            res = read_json(trial / "result.json")
            cfg_path = trial / "config.json"
            cfg = read_json(cfg_path) if cfg_path.is_file() else {}
            dir_task = Path((cfg.get("task") or {}).get("path") or trial.name).name
            res_task = str(res.get("task_name") or "").split("/")[-1]
            entries.append((trial, dir_task))
            if not trial.name.startswith("instance_") or res_task != dir_task:
                needs_bridge = True
        if not needs_bridge:
            continue
        bridge = source_job.parent / "replay-source"
        if bridge.exists():
            shutil.rmtree(bridge)
        for trial, dir_task in entries:
            dest = bridge / f"instance_{trial.name}"
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "result.json").write_text(json.dumps({"task_name": dir_task}), encoding="utf-8")
            patch = trial / "agent" / "model.patch"
            if patch.is_file():
                (dest / "agent").mkdir(exist_ok=True)
                shutil.copy2(patch, dest / "agent" / "model.patch")
        kwargs["source_job"] = str(bridge)
    return updated


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    plan = read_json(args.generate.parent / "plan.json")
    await generate(JobConfig.model_validate(read_json(args.generate)), plan["agent"])
    replay_cfg = prepare_replay_config(read_json(args.config))
    replay = await Job.create(JobConfig.model_validate(replay_cfg))
    await replay.run()


if __name__ == "__main__":
    asyncio.run(main())
