"""把 envscaler/shared/llm.yaml 里的模型配置翻译成各 runner 已有的环境变量。

llm.yaml 按角色（role）给出默认模型，每个模型给出模型名、接口地址和参数；密钥只给出保存它的环境变量名。
节选：

    baseline_solver:   {default: glm-5.3-flash-ark1}       # 角色 → models 下的键
    mobile_solver:     {default: glm-5.3-flash-bigmodel}
    workbuddy_solver:  {default: deepseek-v4.1-flash-workbuddy}
    workbuddy_judge:   {default: deepseek-v4.1-flash-workbuddy}
    jobbench_judge:    {default: deepseek-v4.1-flash-ark}
    baseline_execution: {attempts: 1, workers: 2}
    models:
      glm-5.3-flash-ark1: {provider: openai, base_url: http://127.0.0.1:8317/v1, model: glm-5.3-flash-ark1,
                           api_key_env: <环境变量名>, reasoning_effort: high, thinking: enabled,
                           max_tokens: 16384, context_window: 131072}

"角色"是 runner 眼里的用途（求解、评判），"通道"是 models 下的一个条目：同一个模型经不同出口就是不同通道。
"runner"指读取这些环境变量启动评测的代码，主要是 src/baseline/ 和 WorkBuddy 的运行脚本。

load_settings() 把每个角色翻译成两样东西：
- values：runner 认识的环境变量 → 值。
  变量名由 ROLE_FIELDS 给出，例如 baseline_solver 的 model 字段写到 BASELINE_MODEL_ID；
- credentials：runner 认识的密钥变量名 → llm.yaml 里的 api_key_env。
  只返回名字，密钥值从不进入本模块。

上游是 env_interface/core/solver.py，以及命令行 python3 -m tools.llm_config <llm.yaml 路径>（输出 shell_exports()）。
选通道的规则（角色用哪个通道、POLICY_AGENT_MODEL 和 TEST_SOLVER 这类覆盖变量）在同目录的 model_channels.py 里，这里只做翻译。
本模块只依赖同目录的 machine_config（容器网关）和 model_channels。
"""
import re
import shlex
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

if __package__:
    from . import machine_config
    # 这三个名字是 model_channels 里的规则，在这里接着用：load_settings() 自己调用，已有的调用方也从这里引入。
    from .model_channels import MODEL_FILE, ROLE_OVERRIDE_ENV, channel_for  # noqa: F401
else:
    # 作为脚本直接运行时（例：python3 tools/llm_config.py），tools/ 在 sys.path 的首位。
    import machine_config
    from model_channels import MODEL_FILE, ROLE_OVERRIDE_ENV, channel_for  # noqa: F401


# Docker 网桥上的宿主机地址：容器里要访问宿主机上的服务时用它。
# llm.yaml 里的 base_url 写的是宿主机视角的回环地址（127.0.0.1 或 localhost），而容器里的 127.0.0.1 指向容器自己，所以给容器用的地址要把主机名换成它。
# 它只在这个替换里出现，不写进 llm.yaml；值来自本机设置（configs/machine.toml 的 network.container_gateway）。
def docker_gateway():
    """容器访问宿主机的地址。

    例：本机设置写的是 container_gateway = "172.18.0.1" 时返回 '172.18.0.1'。
    本机没填时抛 MachineConfigError：把回环地址换成空地址只会得到连不上的模型地址，不如在这里说明缺了什么。
    """
    gateway = machine_config.get("network.container_gateway")
    if not gateway:
        raise machine_config.MachineConfigError(
            "本机设置缺 network.container_gateway（容器访问宿主机的地址）："
            "在 configs/machine.toml 的 [network] 下填上，每一项的含义见 configs/machine.example.toml")
    return gateway

# 角色 → (runner 认识的密钥变量名, {runner 的环境变量名: llm.yaml 的模型字段})。
# 五个角色：baseline_solver 是基线的求解模型，mobile_solver 是 MobileGym 的求解模型，
  # workbuddy_solver 和 workbuddy_judge 是 WorkBuddy 的求解与评判模型，jobbench_judge 是 JobBench 的评判模型。
# 各角色用到的字段不同：MOBILE_MODEL_THINKING 来自 thinking；workbuddy_judge 没有 context_window；
# jobbench_judge 只有 model、base_url、reasoning_effort。
ROLE_FIELDS = {
    "baseline_solver": ("BASELINE_MODEL_API_KEY", {
        "BASELINE_MODEL_ID": "model",
        "BASELINE_MODEL_BASE_URL": "base_url",
        "BASELINE_MODEL_REASONING_EFFORT": "reasoning_effort",
        "BASELINE_MODEL_MAX_OUTPUT_TOKENS": "max_tokens",
        "BASELINE_MODEL_CONTEXT_TOKENS": "context_window",
    }),
    "mobile_solver": ("MOBILE_MODEL_API_KEY", {
        "MOBILE_MODEL_ID": "model",
        "MOBILE_MODEL_BASE_URL": "base_url",
        "MOBILE_MODEL_REASONING_EFFORT": "reasoning_effort",
        "MOBILE_MODEL_THINKING": "thinking",
        "MOBILE_MODEL_MAX_OUTPUT_TOKENS": "max_tokens",
        "MOBILE_MODEL_CONTEXT_TOKENS": "context_window",
    }),
    "workbuddy_solver": ("WB_SOLVER_API_KEY", {
        "WB_SOLVER_MODEL_ID": "model",
        "WB_SOLVER_URL": "base_url",
        "WB_SOLVER_REASONING_EFFORT": "reasoning_effort",
        "WB_SOLVER_MAX_OUTPUT_TOKENS": "max_tokens",
        "WB_SOLVER_CONTEXT_TOKENS": "context_window",
    }),
    "workbuddy_judge": ("WB_JUDGE_API_KEY", {
        "WB_JUDGE_MODEL_ID": "model",
        "WB_JUDGE_URL": "base_url",
        "WB_JUDGE_REASONING_EFFORT": "reasoning_effort",
        "WB_JUDGE_MAX_OUTPUT_TOKENS": "max_tokens",
    }),
    "jobbench_judge": ("JUDGE_API_KEY", {
        "JUDGE_MODEL": "model",
        "JUDGE_API_BASE": "base_url",
        "JUDGE_REASONING_EFFORT": "reasoning_effort",
    }),
}


def _is_native_codex_endpoint(endpoint):
    """base_url 是否指向 Codex 的官方端点：主机名是 chatgpt.com 或它的子域。

    这类端点不是 OpenAI 的 chat/completions 接口，路径不能被改写，见 runner_base_url()。
    """
    host = (endpoint.hostname or "").lower()
    return host == "chatgpt.com" or host.endswith(".chatgpt.com")


def runner_base_url(role, base_url):
    """把 llm.yaml 里的一个 base_url 改写成 runner 所在网络里可达、格式也正确的地址。

    两条规则，都只看角色：
    1. baseline_solver 和 jobbench_judge 的模型请求从 Docker 容器里发出：主机名是 127.0.0.1 或 localhost 时换成本机设置的容器网关
         （docker_gateway()），
         端口和路径不变；其他主机名不动。
       例：容器网关是 172.18.0.1 时，'http://127.0.0.1:8317/v1' 改写成 'http://172.18.0.1:8317/v1'。
    2. workbuddy_solver 和 workbuddy_judge 走 OpenAI 的 chat/completions 接口：路径末尾补上 /chat/completions。
       补之前先去掉尾部的斜杠和已有的 /chat/completions，所以不会重复。
       例：'…/v1' → '…/v1/chat/completions'，'…/v1/chat/completions/' → '…/v1/chat/completions'。
       Codex 官方端点（_is_native_codex_endpoint()）不是这个接口，原样返回。

    mobile_solver 两条规则都不适用，base_url 原样返回。
    """
    endpoint = urlsplit(base_url)
    if role in ("baseline_solver", "jobbench_judge") and endpoint.hostname in ("127.0.0.1", "localhost"):
        gateway = docker_gateway()
        host = f"{gateway}:{endpoint.port}" if endpoint.port else gateway
        endpoint = endpoint._replace(netloc=host)
    if role.startswith("workbuddy_") and not _is_native_codex_endpoint(endpoint):
        path = endpoint.path.rstrip("/").removesuffix("/chat/completions")
        endpoint = endpoint._replace(path=path + "/chat/completions")
    return endpoint.geturl()


def direct_workbuddy_url(base_url):
    """WorkBuddy"直接模式"下，容器里的 OpenCode 访问宿主机模型端点用的地址。

    与 runner_base_url() 的区别是不看角色：直接模式一定是容器访问宿主机，所以回环主机名总是换成本机设置的容器网关（docker_gateway()），
      路径总是补成 /chat/completions（Codex 官方端点原样返回）。
    结果写进 DIRECT_SOLVER_URL，只有 workbuddy_solver 有。
    """
    endpoint = urlsplit(base_url)
    if endpoint.hostname in ("127.0.0.1", "localhost"):
        gateway = docker_gateway()
        host = f"{gateway}:{endpoint.port}" if endpoint.port else gateway
        endpoint = endpoint._replace(netloc=host)
    if _is_native_codex_endpoint(endpoint):
        return endpoint.geturl()
    path = endpoint.path.rstrip("/").removesuffix("/chat/completions")
    return endpoint._replace(path=path + "/chat/completions").geturl()


def load_settings(path=None):
    """读取 llm.yaml，返回 (values, credentials)。

    values 是 runner 环境变量名 → 字符串，数字也转成字符串。
    以当前的 llm.yaml 为例（节选，网关地址不展开）：
        {'BASELINE_MODEL_ID': 'glm-5.3-flash-ark1',
         'BASELINE_MODEL_BASE_URL': 'http://<容器网关>:8317/v1',
         'BASELINE_MODEL_REASONING_EFFORT': 'high', 'BASELINE_MODEL_MAX_OUTPUT_TOKENS': '16384',
         'BASELINE_MODEL_CONTEXT_TOKENS': '131072', 'BASELINE_MODEL_HTTPS_PROXY': '',
         …, 'BASELINE_ATTEMPTS': '1'}
    credentials 是 {密钥变量名: llm.yaml 的 api_key_env}，例：{'BASELINE_MODEL_API_KEY': <环境变量名>, …}。

    每个角色依次做：
    1. 选通道：channel_for()，规则在 model_channels.py（workbuddy_solver 依次看 POLICY_AGENT_MODEL、TEST_SOLVER、WORKBUDDY_SOLVER_MODEL，都没有时用角色的 default）。
       它不在 models 里时抛 KeyError，消息列出全部可用通道，
         例：KeyError("Unknown model 'nope' for role 'baseline_solver'; available: …")；
    2. 记下密钥变量名。
       api_key_env 必须是合法的环境变量名（[A-Za-z_][A-Za-z0-9_]*），否则抛 ValueError，因为 shell_exports() 会把它拼进 ${…} 展开；
    3. base_url 经 runner_base_url() 改写；
    4. 按字段落环境变量。
       映射里的每个字段都必须在通道里存在，缺了就抛 KeyError（键名就是缺的字段）：
       例如通道没写 thinking 时，mobile_solver 报 KeyError('thinking')；
    5. 角色专属的变量：workbuddy_solver 加 DIRECT_SOLVER_URL 和 WB_SOLVER_HTTPS_PROXY；
         baseline_solver、mobile_solver 和 workbuddy_solver 把通道的 proxy_url 写成 *_MODEL_HTTPS_PROXY 或 WB_SOLVER_HTTPS_PROXY，
         通道没有 proxy_url 时是空串，runner 读到空串就不走代理。
         例：通道写了 proxy_url 时，workbuddy_solver 得到 'WB_SOLVER_HTTPS_PROXY': '<代理地址>'，没写时是 ''。

    最后从 baseline_execution 取 attempts、workers，写成 BASELINE_ATTEMPTS、BASELINE_WORKERS。
    llm.yaml 没有这一节时回退到 baseline_solver 一节，但那一节没有这两个键，同样会抛 KeyError。
    """
    config = yaml.safe_load(Path(path or MODEL_FILE).read_text(encoding="utf-8"))
    values, credentials = {}, {}
    for role, (key, fields) in ROLE_FIELDS.items():
        model_key = channel_for(role, config)[0]
        # 复制一份再改 base_url，config 里的原值不动；下面 DIRECT_SOLVER_URL 还要用原始地址（source_base_url）。
        model = dict(config["models"][model_key])
        source = model["api_key_env"]
        if not isinstance(source, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", source):
            raise ValueError(f"{role}.api_key_env must name an environment variable")
        credentials[key] = source
        source_base_url = model["base_url"]
        model["base_url"] = runner_base_url(role, source_base_url)
        # 映射到的每个字段都必须在通道里存在：缺了就在这里抛 KeyError，键名是缺的那个字段。
        values.update({variable: str(model[field]) for variable, field in fields.items()})
        if role == "workbuddy_solver":
            # 直接模式下 OpenCode 容器通过本机设置的容器网关访问宿主机上的模型端点。
            values["DIRECT_SOLVER_URL"] = direct_workbuddy_url(source_base_url)
            # 通道的 proxy_url 是从宿主机发请求时要经过的代理地址：有的接口直连不通、只能经代理访问时写上；通道没写时给空串，runner 读到空串就直连。
            values["WB_SOLVER_HTTPS_PROXY"] = model.get("proxy_url") or ""
        if role == "baseline_solver":
            # 通道的 proxy_url 是项目 Docker 网络内的 HTTPS 代理地址；通道没写时给空串，runner 读到空串就不走代理。
            values["BASELINE_MODEL_HTTPS_PROXY"] = model.get("proxy_url") or ""
        if role == "mobile_solver":
            values["MOBILE_MODEL_HTTPS_PROXY"] = model.get("proxy_url") or ""
    execution = config.get("baseline_execution", config["baseline_solver"])
    values["BASELINE_ATTEMPTS"] = str(execution["attempts"])
    values["BASELINE_WORKERS"] = str(execution["workers"])
    return values, credentials


def shell_exports(path):
    """输出一行 export 语句：列出全部 runner 变量，密钥只写变量引用。

    例（节选）：
        export BASELINE_MODEL_ID=glm-5.3-flash-ark1 BASELINE_MODEL_HTTPS_PROXY='' …
        JUDGE_REASONING_EFFORT=medium BASELINE_MODEL_API_KEY="${<环境变量名>-}" …
    值经 shlex.quote 处理（空串会变成 ''）。
    密钥不展开成值，而是写成 ${变量-} 的引用：shell 在加载私有的 .env 之后才展开它，变量没有设置时得到空串而不是报错。
    所以这一行里不含任何密钥值。
    """
    values, credentials = load_settings(path)
    # 普通变量直接给值，密钥变量给 ${…-} 引用，交给 shell 在加载私有 .env 之后展开。
    assignments = [f"{name}={shlex.quote(value)}" for name, value in values.items()]
    assignments.extend(f'{name}="${{{source}-}}"' for name, source in credentials.items())
    return "export " + " ".join(assignments)


if __name__ == "__main__":
    print(shell_exports(sys.argv[1]))
