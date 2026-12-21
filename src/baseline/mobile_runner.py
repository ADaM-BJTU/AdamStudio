"""Bridge OpenCode screenshots and actions to the pinned native runners."""
import argparse
import asyncio
import json
import os
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .core import read_json, write_json
from .mobile_opencode import opencode, stop_process


@contextmanager
def phone(runtime, run):
    # 用本评测的 Node 启动 Vite，并为每次运行分配独立端口。
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    node = runtime / "node/bin/node"
    opener = build_opener(ProxyHandler({}))
    with (run / "simulator.log").open("w") as log, subprocess.Popen(
        [str(node), "node_modules/vite/bin/vite.js", "--host", "127.0.0.1",
         "--port", str(port), "--strictPort"],
        stdout=log, stderr=subprocess.STDOUT,
    ) as process:
        try:
            for _ in range(180):
                if process.poll() is not None:
                    raise RuntimeError("Simulator stopped. See simulator.log")
                try:
                    with opener.open(url, timeout=1):
                        break
                except (OSError, URLError):
                    time.sleep(0.5)
            else:
                raise RuntimeError("Simulator did not become ready")
            yield url
        finally:
            stop_process(process)


class MobileGymOpenCode:
    def __init__(self, vision):
        self.vision = vision
        self.task_id = ""
        self.step = 0

    def chat(self, messages, args):
        # Native GenericAgent builds a text prompt and parses the action returned here.
        self.step += 1
        content = messages[-1]["content"]
        image = next(part["image_url"]["url"] for part in content if part["type"] == "image_url")
        prompt = "\n".join([messages[0]["content"], *(part["text"] for part in content
                                                      if part["type"] == "text")])
        return SimpleNamespace(content=self.vision.act(prompt, image, self.task_id, self.step))


async def mobilegym(vision, run, url, tasks, max_steps):
    from bench_env import factory
    from bench_env.agent.generic import GenericAgent
    from bench_env.config import RunnerConfig
    from bench_env.runner import SerialRunner

    # bench_env.run 的 SerialRunner 继续负责环境、动作执行和 grounded/state 判分。
    bridge = MobileGymOpenCode(vision)

    class ScreenshotAgent(GenericAgent):
        def build_messages(self, obs):
            # Remove routing and state from what the solver sees.
            prompt = f"[任务]\n{self.task}\n[最近的动作]\n{self._format_history()}\n[当前截图]"
            return [{"role": "system", "content": self.SYSTEM_PROMPT},
                    {"role": "user", "content": [{"type": "text", "text": prompt},
                                                {"type": "image_url", "image_url": {"url": obs.image_data_url}}]}]

    class OpenCodeRunner(SerialRunner):
        async def run_episode(self, env, agent, task, *args, **kwargs):
            bridge.task_id = task.id
            bridge.step = 0
            return await super().run_episode(env, agent, task, *args, **kwargs)

    make_agent = factory.create_agent
    def create_agent(config, llm):
        return ScreenshotAgent(llm, make_agent(config, llm).config)

    factory.create_llm = lambda config: bridge
    factory.create_agent = create_agent
    config = RunnerConfig(agent="generic", model_name=vision.model_id, env_url=url,
                          headless=True, no_stream=True, task_ids=tasks,
                          judge_mode="state", eval_mode="grounded", runs_dir=run / "native")
    if max_steps is not None:
        config.max_steps = max_steps
        config.max_steps_explicit = True
    runner = await OpenCodeRunner.from_config(config)
    for result in await runner.run():
        write_result(run, result.task_id, result.success, result.progress, result.error, result.to_dict())


async def mobilegym_plusplus(vision, run, url, tasks, max_steps):
    from bench_env.hybrid_agent.agent import HybridAgentConfig
    from bench_env.hybrid_agent.mobile_use import mobile_use_function
    from bench_env.hybrid_agent.types import FunctionCall, ParsedModelResponse
    from bench_env.hybrid_agent.xml_protocol import ToolCallParseError
    from bench_env.hybrid_benchmark import runner

    # 使用官方 run.sh 底层的 runner。OpenCode 返回的动作只映射到原生 mobile_use。
    schema = mobile_use_function()["function"]["parameters"]

    class ScreenshotAgent:
        def __init__(self):
            self.config = HybridAgentConfig(verbose=False)
            self.task_id = ""

        def reset(self, task):
            self.task = task
            self.history = []
            self.last_messages = []
            self.last_response = ""
            self.step = 0

        def act(self, obs, app_tools, feedback, foreground_app, interaction_mode):
            self.step += 1
            last_ok = feedback.ok if feedback else None
            prompt = (
                "Complete the user's mobile task using the current screenshot. "
                "Return exactly one JSON object of touchscreen arguments and no surrounding text. "
                "Use a top-left origin with each coordinate normalized to 0–1000. "
                "For query tasks, send answer before terminate. "
                f"\nNative action schema: {json.dumps(schema, ensure_ascii=False)}"
                f"\nTask: {self.task}\nRecent actions: {json.dumps(self.history[-6:], ensure_ascii=False)}"
                f"\nPrevious action accepted: {last_ok}"
            )
            self.last_messages = [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": obs.image_data_url}},
            ]}]
            self.last_response = vision.act(prompt, obs.image_data_url, self.task_id, self.step)
            text = self.last_response.lstrip()
            try:
                action, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
                if action.get("action") not in schema["properties"]["action"]["enum"]:
                    raise ValueError("Unknown touchscreen action")
            except (AttributeError, ValueError) as error:
                raise ToolCallParseError(str(error)) from error
            self.history.append(action)
            return ParsedModelResponse("", action["action"], FunctionCall("mobile_use", action), self.last_response)

    # 给 OpenCode 轨迹加上原生题号，单题执行和终态判分仍由上游函数完成。
    evaluate = runner._run_one
    async def run_one(env, agent, task, config, worker_id):
        agent.task_id = task.id
        return await evaluate(env, agent, task, config, worker_id)

    runner._create_agent = lambda config: ScreenshotAgent()
    runner._run_one = run_one
    config = runner.HybridBenchmarkConfig(
        env_url=url, model_base_url="opencode", model_name=vision.model_id,
        interaction_mode="gui_only", suite=",".join(dict.fromkeys(task.split(".")[0] for task in tasks)),
        task_ids=tuple(tasks), headless=True, output_dir=run / "native",
        max_steps=max_steps, reasoning_effort=vision.reasoning_effort,
    )
    for result in await runner.run_benchmark(config):
        write_result(run, result["task_id"], result["success"], result["progress"],
                     result["error"] or result["judge_error"], result)


def write_result(run, task, success, progress, error, native):
    # Unscored infrastructure failures retain their native error and no reward.
    result = {"task_name": task, "native_result": native}
    if error:
        result["exception_info"] = {"exception_type": "MobileBenchmarkError", "exception_message": error}
    else:
        result["verifier_result"] = {"rewards": {"reward": int(success), "progress": progress}}
    write_json(run / "trials" / task / "result.json", result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    plan = read_json(args.run / "plan.json")
    config = read_json(args.run / "native-config.json")
    root = Path(__file__).resolve().parents[2]
    # plan 为每次仿真设置对应的上游工作目录，Node 和 Chromium 在同一评测目录。
    runtime = Path.cwd().parent / "runtime"
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(runtime / "chromium")
    # The Ubuntu 22.04 browser build targets glibc 2.35.
    os.environ.setdefault("PLAYWRIGHT_HOST_PLATFORM_OVERRIDE", "ubuntu22.04-x64")
    os.environ["PATH"] = str(runtime / "node/bin") + os.pathsep + os.environ["PATH"]
    runner = mobilegym if plan["benchmark"] == "mobilegym" else mobilegym_plusplus
    with phone(runtime, args.run) as url, opencode(root, args.run, plan["model"],
                                                 cache_dir=runtime / "opencode-cache") as vision:
        asyncio.run(runner(vision, args.run, url, plan["selected_task_ids"], config.get("max_steps")))
    results = [read_json(path) for path in (args.run / "trials").glob("*/result.json")]
    if len(results) != len(plan["selected_task_ids"]) or any("exception_info" in row for row in results):
        raise SystemExit("A mobile task did not complete its native verifier. Inspect trials/ and native/")


if __name__ == "__main__":
    main()
