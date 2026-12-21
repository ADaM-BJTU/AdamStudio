"""AutomationBench 的后台 worker：在评测自己的虚拟环境里驱动一次模型对话并判分。

由 AutomationBenchService.run 以独立会话启动（用 .venv-ab 的 Python，因为要导入上游 automationbench）：
    python -B -m env_interface.adapters.automationbench.worker <运行目录>

步骤：
1. 读 run.json 与提交时冻结的 plan.json（即 envkit.prepare 的封套），把状态改为 running；
2. 用 plan 初始化模拟世界（Session），把 ep.prompt 与 ep.tools 交给项目默认求解模型，循环最多 max_turns（50）轮；
   每轮把模型返回的工具调用经 ep.call 真正执行，结果原样写回对话；
3. 模型不再调用工具或达到轮数上限后调用 ep.grade()，得到 partial_credit 与 0/1 的 passed；
4. 把试次结果写进 run.json（results 列表）、原生 result.json 与 agent/trajectory.json，状态写 completed；
   任何异常把 run.json 写 error 并抛出，详情落在 launch.log。

凭据只从环境变量读（变量名来自 llm.yaml），不写进 run.json、plan.json 或日志。
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from tools.records import identifier, now, read_json, write_json

from ...core.runs import finish
from ...core.solver import project_solver
from .environment import from_prepared

#: 项目根：本文件在 env_interface/adapters/automationbench/ 下，上三级就是项目根。
REPO_ROOT = Path(__file__).resolve().parents[3]


def _text(content) -> str:
    """把消息内容（字符串或分段列表）拼成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content)
    if isinstance(content, dict):
        return str(content.get("text") or "")
    return "" if content is None else str(content)


def chat(settings: dict, api_key: str, messages: list[dict], tools: list[dict]) -> dict:
    """向项目默认求解模型发一次带工具定义的 chat/completions 请求，返回解析后的响应体。

    走 WB_SOLVER_URL（已是 .../chat/completions），超时 300 秒。
    通道在 llm.yaml 里写了 proxy_url 时（这里读到 WB_SOLVER_HTTPS_PROXY）经那个代理转发：有的接口从本机直连不通。
    没写时不使用任何代理：默认的 WB_SOLVER_URL 是本机网关，不该绕到环境里的代理上去。
    """
    body = {
        "model": settings["WB_SOLVER_MODEL_ID"],
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "max_tokens": int(settings["WB_SOLVER_MAX_OUTPUT_TOKENS"]),
    }
    effort = settings.get("WB_SOLVER_REASONING_EFFORT")
    if effort:
        body["reasoning_effort"] = effort
    request = Request(settings["WB_SOLVER_URL"], data=json.dumps(body).encode("utf-8"), headers={
        "Authorization": "Bearer " + api_key,
        "Content-Type": "application/json",
    })
    proxy = settings.get("WB_SOLVER_HTTPS_PROXY")
    opener = build_opener(ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
    try:
        with opener.open(request, timeout=300) as response:
            return json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"模型接口返回 HTTP {error.code}") from None


async def play(plan: dict, settings: dict, api_key: str) -> dict:
    """跑完一遍对话并判分，返回试次记录与轨迹步骤。"""
    session = await from_prepared(plan)
    messages = [{"role": item.get("role", "user"), "content": _text(item.get("content"))} for item in session.prompt]
    tools = session.tools
    max_turns = int(plan["runtime"]["max_turns"])
    steps: list[dict] = [{
        "source": "user",
        "message": "\n\n".join(f"[{item['role']}]\n{item['content']}" for item in messages),
    }]
    turns = 0
    tool_calls_count = 0
    input_tokens = 0
    output_tokens = 0
    while turns < max_turns:
        response = chat(settings, api_key, messages, tools)
        turns += 1
        usage = response.get("usage") or {}
        input_tokens += int(usage.get("prompt_tokens") or 0)
        output_tokens += int(usage.get("completion_tokens") or 0)
        choice = (response.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = _text(message.get("content"))
        reasoning = message.get("reasoning_content") or ""
        tool_calls = message.get("tool_calls") or []
        step: dict = {"source": "agent", "reasoning_content": reasoning, "message": content}
        assistant = {"role": "assistant", "content": content}
        if tool_calls:
            assistant["tool_calls"] = [
                {"id": call.get("id"), "type": "function",
                 "function": {"name": call.get("function", {}).get("name", ""),
                              "arguments": call.get("function", {}).get("arguments") or "{}"}}
                for call in tool_calls
            ]
        messages.append(assistant)
        if tool_calls:
            step["tool_calls"] = []
            observation = {"results": []}
            for call in assistant["tool_calls"]:
                name = call["function"]["name"]
                raw_arguments = call["function"]["arguments"]
                try:
                    arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
                    if not isinstance(arguments, dict):
                        raise ValueError("arguments must be an object")
                except ValueError as exc:
                    arguments = None
                    result = json.dumps({"error": f"工具参数不是合法 JSON 对象：{exc}"}, ensure_ascii=False)
                if arguments is not None:
                    try:
                        value = session.call(name, arguments)
                        result = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    except Exception as exc:  # 工具执行失败时把错误回给模型，而不是打断整次试次
                        result = json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
                step["tool_calls"].append({
                    "tool_call_id": call["id"],
                    "function_name": name,
                    "arguments": arguments if arguments is not None else raw_arguments,
                })
                observation["results"].append({"source_call_id": call["id"], "content": result})
                messages.append({
                    "role": "tool", "tool_call_id": call["id"], "name": name, "content": result,
                })
                tool_calls_count += 1
            step["observation"] = observation
        steps.append(step)
        if not tool_calls:
            break
    grade = session.grade()
    results = session.state.get("_assertion_results") or []
    scored = [item for item in results if not item.get("excluded")]
    tests = {
        "tests": len(scored),
        "passed": sum(1 for item in scored if item.get("passed")),
        "failed": sum(1 for item in scored if not item.get("passed")),
    }
    return {
        "passed": bool(grade["passed"]),
        "partial_credit": float(grade["partial_credit"]),
        "turns": turns,
        "tool_calls": tool_calls_count,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "tests": tests,
        "steps": steps,
    }


def main(directory: Path) -> None:
    record = read_json(directory / "run.json")
    record.update(status="running", pid=os.getpid(), started_at=now())
    write_json(directory / "run.json", record)
    try:
        settings, credential = project_solver(REPO_ROOT)
        api_key = os.environ.get(credential)
        if not api_key:
            raise RuntimeError(f"缺少模型凭据环境变量：{credential}")
        plan = read_json(directory / "plan.json")
        task_id = identifier(record["task_id"])
        started = now()
        outcome = asyncio.run(play(plan, settings, api_key))
        finished = now()
        trial = f"{task_id}-trial-0"
        trial_dir = directory / "native" / f"{task_id}__trial0"
        write_json(trial_dir / "result.json", {
            "task_name": task_id,
            "trial": trial,
            "rewards": {"reward": 1.0 if outcome["passed"] else 0.0},
            "partial_credit": outcome["partial_credit"],
            "error": None,
            "started_at": started,
            "finished_at": finished,
        })
        write_json(trial_dir / "agent" / "trajectory.json", {"steps": outcome["steps"]})
        row = {
            "trial": trial,
            "reward": 1.0 if outcome["passed"] else 0.0,
            "error": None,
            "steps": outcome["turns"],
            "tool_calls": outcome["tool_calls"],
            "input_tokens": outcome["input_tokens"],
            "output_tokens": outcome["output_tokens"],
            "started_at": started,
            "finished_at": finished,
            "receipts": [],
            "tests": outcome["tests"],
            "partial_credit": outcome["partial_credit"],
        }
        finish(directory, record, "completed", results=[row],
               summary={"attempted": 1, "requested": 1, "passed": int(outcome["passed"])})
    except Exception as exc:
        finish(directory, record, "error", error=f"{type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__":
    main(Path(sys.argv[1]))
