"""llm.yaml 里"角色当前用哪个通道"。

llm.yaml 按角色（role）给出默认模型，每个模型给出模型名、接口地址和参数；密钥只给出保存它的环境变量名。
"角色"是 runner 眼里的用途（求解、评判），"通道"是 models 下的一个条目：同一个模型经不同出口就是不同通道。
节选：

    workbuddy_solver:  {default: deepseek-v4.1-flash-workbuddy}
    models:
      deepseek-v4.1-flash-workbuddy: {provider: openai, base_url: <接口地址>, model: deepseek-v4.1-flash-workbuddy,
                                      api_key_env: <环境变量名>, proxy_url: <代理地址>, reasoning_effort: high}

角色可以用环境变量换成另一个通道（ROLE_OVERRIDE_ENV）。评测和 runner 按同一条规则选通道：channel_for()。
例：.env 里设了 TEST_SOLVER=<通道名> 时，channel_for('workbuddy_solver') 返回那个通道；
    环境变量都没设时返回角色的 default，即上面的 deepseek-v4.1-flash-workbuddy。

谁在用：
- tools/llm_config.py 的 load_settings()：把选中的通道翻译成 runner 认识的环境变量；
- 自己直接调模型的评测适配器（例：env_interface/adapters/tau2bench/service.py）：取接口地址和凭据的环境变量名，
  这样接口地址只写在 llm.yaml 里，换通道不用改评测配置。

单独成一个小模块的原因：Studio 后端只在启动时导入 tools/ 下已有的模块，适配器却按源码改动热加载（env_interface/registry.py）。
适配器要用的接口放在这里，llm_config.py 怎么改都不会让适配器加载失败；改了本文件仍然要重启 Studio。
本模块不依赖项目里的其他包。
"""
import os
from pathlib import Path

import yaml

#: llm.yaml 的位置；channel_for() 不给路径时读它。
MODEL_FILE = Path(__file__).resolve().parents[1] / "envscaler" / "shared" / "llm.yaml"

# 可以用环境变量把某个角色的默认模型换成 models 里的另一个通道，目前只有 workbuddy_solver（原生评测都跟着它）。
# 按顺序看，取第一个设了值的：
# - POLICY_AGENT_MODEL：评估 Agent 试跑时指定的通道，提交的那一刻写进环境，后台 worker 继承之后立刻恢复
#   （env_interface/evalagent/testrun.py 的 _policy_run_context）；
# - TEST_SOLVER：测试专用的求解模型，只想用某个小额度通道跑一两道题时设它，例：TEST_SOLVER=<通道名>；
# - WORKBUDDY_SOLVER_MODEL：原来的那个覆盖变量。
ROLE_OVERRIDE_ENV = {
    "workbuddy_solver": ("POLICY_AGENT_MODEL", "TEST_SOLVER", "WORKBUDDY_SOLVER_MODEL"),
}


def channel_for(role, path=None):
    """某个角色当前用的通道：返回 (通道名, 通道的字段, 凭据的环境变量名)。

    选通道的规则只有这一条：ROLE_OVERRIDE_ENV 里排在前面的环境变量，其次角色的 default。
    例：.env 里设了 TEST_SOLVER=<通道名> 时，channel_for('workbuddy_solver') 返回的就是那个通道；
        评估 Agent 试跑时设了 POLICY_AGENT_MODEL 的话，它排在更前，返回的是它指定的通道。
    path 可以是文件路径，也可以直接传读好的配置（load_settings() 里就这样用）。
    角色的通道不在 models 里时抛 KeyError，消息里列出全部可用通道。
    """
    config = path if isinstance(path, dict) else yaml.safe_load(Path(path or MODEL_FILE).read_text(encoding="utf-8"))
    overrides = ROLE_OVERRIDE_ENV.get(role) or ()
    # 例：workbuddy_solver 在 TEST_SOLVER 和 WORKBUDDY_SOLVER_MODEL 都设了时用 TEST_SOLVER 的；两个都没设时下面用角色的 default。
    override_name = next((os.environ.get(name, "").strip() for name in overrides if os.environ.get(name, "").strip()), "")
    model_key = override_name or config[role]["default"]
    if model_key not in config["models"]:
        available = ", ".join(sorted(config["models"]))
        raise KeyError(f"Unknown model {model_key!r} for role {role!r}; available: {available}")
    model = config["models"][model_key]
    return model_key, dict(model), model["api_key_env"]
