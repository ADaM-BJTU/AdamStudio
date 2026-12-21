"""RRSI · Terminus-2 在 Terminal-Bench 上的宿主机智能体配置；只有登记过的快照参与运行。

Terminal-Bench 的运行器（env_interface/adapters/terminal_bench/runner.py 的 _prepare_job）为一次运行准备 Harbor 作业时，
  把运行记录里的 config 和提交时保存的 snapshot 交给 agent_config()，返回值成为作业里 agents 列表的第一项。
RRSI 是"宿主机智能体"：Python 代码在 Harbor 的 worker 进程里运行，不像 ACP 智能体那样在任务容器里安装；
它通过 LiteLLM 的 OpenAI 通道调用模型，再在任务环境里执行命令。

返回的字典会原样写进作业文件（相对评测 output 的 task-packages/runs/<run_id>/native/config.json），所以里面不能有密钥：密钥只放进 worker 进程的环境变量。
运行器拿到它之后还会往里面追加 override_timeout_sec，以及 kwargs 里的 input_uploads、environment_probe、v2_stage 等题包相关字段。
"""
import os
import sys

from . import profile as rrsi


def agent_config(config, snapshot):
    """按运行记录里的版本与模型生成 Harbor 智能体配置；凭据只进当前进程环境。

    config 是运行记录的 config 字段，snapshot 是提交这次运行时保存下来的 resolve() 结果。
    一份真实的 config：
        {"harness_revision": "be50316e1db05914068a973f322770ef08ed7ba1", "model": "glm-5.3-flash-workbuddy",
         "reasoning_effort": "high", "output_tokens": 32768, "context_window": 131072, "repeats": 1, …}
    用它得到的返回值（api_base 取自 llm.yaml 里该模型的 base_url，这里不展开）：

        {"import_path": "env_interface.adapters.terminal_bench.rrsi_agent:PackageRRSI",
         "model_name": "openai/glm-5.3-flash-workbuddy",
         "kwargs": {"api_base": …, "llm_kwargs": {"num_retries": 10},
                    "llm_call_kwargs": {"reasoning_effort": "high", "max_tokens": 32768},
                    "model_info": {"max_input_tokens": 131072, "max_output_tokens": 32768,
                                   "litellm_provider": "openai", "mode": "chat"}}}

    依次做四件事，任何一步不满足都抛 ValueError：
    1. resolve(config["harness_revision"]) 重新解析版本，并要求结果与 snapshot 完全相等，否则报"RRSI 版本与提交时的快照不一致"。
       提交之后登记表如果被改动，运行在这里停下，而不是悄悄换一个与计划不同的版本；
    2. model(config["model"]) 取模型通道；它不在 MODELS 里时报"未配置的 RRSI 模型"；
    3. 到进程环境里取 api_key_env 指定的变量，取不到报"缺少 RRSI 模型凭据：<环境变量名>"；
    4. 把快照目录插到 sys.path 最前面，让 import harbor_terminus2 导到的是这个 commit。

    model_name 的前缀 'openai/' 与 model_info 里的 litellm_provider、mode 一起告诉 LiteLLM：按 OpenAI 的 chat 接口调用 api_base。
    model_info 用来向 LiteLLM 登记这个自定义模型（上下文长度与输出上限）。
    """
    info = rrsi.resolve(config["harness_revision"])
    if info != snapshot:
        raise ValueError("RRSI 版本与提交时的快照不一致")
    model = rrsi.model(config["model"])
    key = os.environ.get(model["api_key_env"])
    if not key:
        raise ValueError("缺少 RRSI 模型凭据：" + model["api_key_env"])
    # 密钥只放进当前 worker 进程的环境，LiteLLM 的 openai 通道从 OPENAI_API_KEY 读它。
    # 返回值会原样写进作业文件（native/config.json），所以 kwargs 里不放密钥，任务容器里也不会有。
    os.environ["OPENAI_API_KEY"] = key
    # 让 LiteLLM 使用包内自带的模型价格表，启动时不联网获取。
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    # 导入时不写 __pycache__：快照里的文件是只读的（0o400），目录里不该多出字节码。
    sys.dont_write_bytecode = True
    # 一个 Harbor worker 只处理一个版本，所以把快照目录插到 sys.path 最前面不会与别的版本冲突。
    sys.path.insert(0, str(rrsi.REGISTRY / info["commit"]))
    return {
        "import_path": "env_interface.adapters.terminal_bench.rrsi_agent:PackageRRSI",
        "model_name": "openai/" + model["model"],
        "kwargs": {
            "api_base": model["base_url"], "llm_kwargs": {"num_retries": 10},
            "llm_call_kwargs": {"reasoning_effort": config["reasoning_effort"], "max_tokens": config["output_tokens"]},
            "model_info": {"max_input_tokens": config["context_window"], "max_output_tokens": config["output_tokens"],
                           "litellm_provider": "openai", "mode": "chat"},
        },
    }
