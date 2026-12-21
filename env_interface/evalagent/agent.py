"""评估 Agent 的运行器：用项目钉住的 OpenCode 起一次无头会话，让模型在受控权限下读卷宗、产出结构化结果。

模型通道取自 envscaler/shared/llm.yaml 的 models 一节（调用方给通道的键名，本模块不写死模型名），
拼成 OpenCode 的 provider 配置经 OPENCODE_CONFIG_CONTENT 注入：从仓库根目录直接起 opencode 读不到 env_studio/opencode.json，
会落到个人全局配置的默认模型，所以必须显式注入。

会话进程用一份干净的环境变量启动，和 Studio 启动常驻服务时的做法一致：
- HOME 与全部 XDG 目录指向 cache/evalagent/opencode/ 下的隔离目录，不读写个人的 OpenCode 配置和会话库；
- 只带 PATH、LANG、NO_PROXY 和通道引用的那一个凭据变量（按变量名从当前进程的环境里取值）；
- 凭据的值只放进子进程的环境，不进配置内容、日志和返回值。

Agent 的定义（提示词与权限）在 .opencode/agents/evaluator.md（只读）和 evaluator-builder.md（只能在草稿副本里改文件）；
从仓库根目录启动时它们随项目的 .opencode/ 目录一起加载。
一次调用的输出事件流（--format json，一行一个事件）落在 log_dir 下，text 事件拼起来是模型的最终回复。

例：Runner(<项目根>, <通道键>, <日志目录>).run("evaluator", <提示>) 返回

    {'ok': True, 'text': '{"gaps": […]}', 'json': {'gaps': […]}, 'tool_calls': [('read', 'completed'), …],
     'tokens': {'input': 13815, 'output': 64, 'reasoning': 124, 'cache': 0}, 'duration_sec': 16.2, 'log': <事件流文件>}

上游是 round.py；下游是 harnesses/opencode（可执行文件）和 envscaler/shared/llm.yaml（模型通道）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import time
from typing import Any

import yaml

from harnesses.opencode.profile import binary
from tools.records import new_id

# 配置里 provider 和模型的别名：真实的模型号只在 llm.yaml 里。
PROVIDER = "evalagent"
MODEL = "solver"
# llm.yaml 相对项目根的位置。
LLM_YAML = Path("envscaler") / "shared" / "llm.yaml"
# 隔离目录相对项目根的位置（cache/ 不进 Git）。
ISOLATION = Path("cache") / "evalagent" / "opencode"


class AgentError(RuntimeError):
    """评估 Agent 的调用失败：可执行文件缺失、凭据变量没有设置、进程超时或被信号终止、回复里没有合法 JSON。"""


def channel(repo_root: Path, model_key: str) -> dict[str, Any]:
    """读 llm.yaml 里 models[<通道键>]，返回 OpenAI 兼容通道需要的字段。

    例：channel(<项目根>, <某个通道>) 返回 {'key': <通道键>, 'model': <模型号>, 'base_url': <接口地址>,
        'api_key_env': <凭据的环境变量名>, 'reasoning_effort': 'high', 'max_tokens': 128000, 'context_window': 328000}。
    通道不存在时抛 KeyError，消息列出全部可用通道；通道不是 OpenAI 兼容接口时抛 ValueError。
    """
    config = yaml.safe_load((Path(repo_root) / LLM_YAML).read_text(encoding="utf-8"))
    models = config.get("models") or {}
    if model_key not in models:
        raise KeyError(f"llm.yaml 里没有通道 {model_key!r}；可用：" + ", ".join(sorted(models)))
    entry = dict(models[model_key])
    if entry.get("provider") != "openai":
        raise ValueError(f"通道 {model_key!r} 的 provider 是 {entry.get('provider')!r}，评估 Agent 只会走 OpenAI 兼容接口")
    return {
        "key": model_key,
        "model": str(entry["model"]),
        "base_url": str(entry["base_url"]),
        "api_key_env": str(entry["api_key_env"]),
        "reasoning_effort": str(entry.get("reasoning_effort") or "high"),
        "max_tokens": int(entry.get("max_tokens") or 32000),
        "context_window": int(entry.get("context_window") or 128000),
    }


def config_content(ch: dict[str, Any]) -> str:
    """把一个通道写成 OpenCode 的整份配置（只启用这一个 provider，默认模型指向它）。"""
    effort = ch["reasoning_effort"]
    provider = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "Evaluator agent model",
        "options": {"baseURL": ch["base_url"], "apiKey": "{env:%s}" % ch["api_key_env"]},
        "models": {MODEL: {
            "id": ch["model"], "name": ch["model"], "tool_call": True, "reasoning": True,
            "limit": {"context": ch["context_window"], "output": ch["max_tokens"]},
            "variants": {effort: {"reasoningEffort": effort}},
        }},
    }
    return json.dumps({
        "$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled",
        "enabled_providers": [PROVIDER], "model": f"{PROVIDER}/{MODEL}#{effort}",
        "provider": {PROVIDER: provider},
    })


def environment(repo_root: Path, api_key_env: str, namespace: str = "") -> dict[str, str]:
    """起会话进程用的干净环境变量；凭据变量在当前进程的环境里没有值时抛 AgentError，消息里只有变量名。

    namespace 给出时，隔离目录是 cache/evalagent/opencode/<namespace>/：同时跑着几个驱动进程时各用各的会话库，互不相扰。
    """
    base = Path(repo_root) / ISOLATION / namespace
    dirs = {"HOME": base / "home", "TMPDIR": base / "tmp", "XDG_DATA_HOME": base / "data", "XDG_STATE_HOME": base / "state",
            "XDG_CACHE_HOME": base / "cache", "XDG_CONFIG_HOME": base / "config"}
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    secret = os.environ.get(api_key_env, "")
    if not secret:
        raise AgentError(f"环境变量 {api_key_env} 没有设置：先加载模型环境（source envscaler/load-model-env.sh）")
    env = {name: str(path) for name, path in dirs.items()}
    for name in ("PATH", "LANG", "NO_PROXY", "no_proxy"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    env.update({api_key_env: secret, "OPENCODE_DISABLE_AUTOUPDATE": "true", "OPENCODE_DISABLE_MODELS_FETCH": "true",
                "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true"})
    return env


def extract_json(text: str) -> Any:
    """从模型回复里取出 JSON 对象或数组：先按原文解析，不行再去掉 ``` 围栏，再不行截取第一对平衡的括号。

    例：'```json\\n{"a": 1}\\n```' 与 '结果如下：{"a": 1}' 都返回 {'a': 1}；找不到时抛 ValueError。
    """
    candidates = [text.strip()]
    if "```" in text:
        candidates.append(text.split("```")[1].removeprefix("json").strip())
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except ValueError:
            pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth = 0
        for index in range(start, len(text)):
            if text[index] == opener:
                depth += 1
            elif text[index] == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:index + 1])
                    except ValueError:
                        break
    raise ValueError("回复里没有找到合法的 JSON：" + text[:200])


def _scrub(err_path: Path) -> None:
    """把会话进程标准错误里带本地服务口令的那几行抹掉后再留在磁盘上。

    会话进程启动时会在标准错误里打印一行本地服务的地址和口令；口令只在那一次会话里有用，但不该留在日志里。
    例：'opencode server password: xxxx' 变成 'opencode server password: [已抹去]'。
    """
    marker = "server password"
    try:
        text = err_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    if marker not in text:
        return
    lines = [line.split(marker)[0] + marker + ": [已抹去]" if marker in line else line for line in text.splitlines()]
    err_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class Runner:
    """无头 OpenCode 的调用入口：每次 run() 起一个独立进程，结束后返回结构化结果。"""

    def __init__(self, repo_root: Path, model_key: str, log_dir: Path, namespace: str = ""):
        """保存项目根、通道和事件流的落盘目录（隔离目录按 namespace 分开）；通道读不出时立刻抛错。"""
        self.repo_root = Path(repo_root)
        self.channel = channel(self.repo_root, model_key)
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.env = environment(self.repo_root, self.channel["api_key_env"], namespace)
        self.config = config_content(self.channel)
        self.model_ref = f"{PROVIDER}/{MODEL}#{self.channel['reasoning_effort']}"

    def run(self, agent: str, prompt: str, *, timeout_sec: float = 1200.0, label: str = "") -> dict[str, Any]:
        """起一次会话并等它结束，返回模块说明里的结果字典。

        prompt 经 "--" 之后的参数传入；超过 timeout_sec 秒先 SIGTERM、再等 10 秒 SIGKILL 整个进程组，结果里 ok 为 False。
        事件流写到 log_dir/<label>-<运行编号>.jsonl，标准错误写到同名 .err。
        """
        stem = f"{label}-{new_id('agent')}" if label else new_id("agent")
        events_path = self.log_dir / f"{stem}.jsonl"
        err_path = self.log_dir / f"{stem}.err"
        command = [str(binary()), "run", "--standalone", "--auto", "--format", "json",
                   "--agent", agent, "--model", self.model_ref, "--", prompt]
        env = {**self.env, "OPENCODE_CONFIG_CONTENT": self.config}
        started = time.monotonic()
        timed_out = False
        with events_path.open("wb") as out, err_path.open("wb") as err:
            proc = subprocess.Popen(command, cwd=self.repo_root, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    start_new_session=True)
            try:
                proc.wait(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                timed_out = True
                self._terminate(proc)
        _scrub(err_path)
        return {**self._parse(events_path), "ok": not timed_out and proc.returncode == 0, "returncode": proc.returncode,
                "timed_out": timed_out, "duration_sec": round(time.monotonic() - started, 1), "log": str(events_path),
                "model": self.channel["model"], "channel": self.channel["key"], "agent": agent}

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        """结束整个进程组：先 SIGTERM，10 秒内没退出再 SIGKILL。"""
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
            return
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass

    @staticmethod
    def _parse(events_path: Path) -> dict[str, Any]:
        """把事件流整理成 text、tool_calls、tokens、json 四项；文件读不出时各项为空。"""
        texts: list[str] = []
        tool_calls: list[list[str]] = []
        tokens = {"input": 0, "output": 0, "reasoning": 0, "cache": 0}
        try:
            lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            part = event.get("part") or {}
            kind = event.get("type")
            if kind == "text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif kind == "tool_use":
                state = part.get("state") or {}
                tool_calls.append([str(part.get("tool")), str(state.get("status")), str(state.get("error") or "")[:160]])
            elif kind == "step_finish":
                usage = part.get("tokens") or {}
                for name in ("input", "output", "reasoning"):
                    tokens[name] += int(usage.get(name) or 0)
                tokens["cache"] += int((usage.get("cache") or {}).get("read") or 0)
            elif kind == "error":
                texts.append("")
                tool_calls.append(["<error>", "error", str(event.get("error"))[:300]])
        text = "".join(texts)
        try:
            parsed = extract_json(text)
        except ValueError:
            parsed = None
        return {"text": text, "json": parsed, "tool_calls": tool_calls, "tokens": tokens}
