"""项目默认求解模型：原生执行框架沿用 envscaler/shared/llm.yaml 里的 workbuddy 求解配置。

"原生执行框架"（spec.runs.native_profile）不让调用方挑模型，用的是项目配置里给 workbuddy_solver 这个角色选定的模型。
上游是 WorkBuddy 适配器和标准文本题的适配器（adapters/workbuddy/adapter.py、adapters/text_tasks.py）：它们用返回的模型标识做 run_profiles() 的展示名，
  用返回的环境变量名检查凭据是否就位。
下游是 tools.llm_config.load_settings：它只读 llm.yaml，不读 .env，所以这里得到的是模型参数和"凭据放在哪个环境变量里"，没有任何密钥的值。
"""
from tools.llm_config import load_settings


def project_solver(repo_root):
    """返回 (求解模型参数, 保存其凭据的环境变量名)。

    settings 是 load_settings 翻译出的"环境变量名 → 值"字典，
      键如 WB_SOLVER_MODEL_ID、WB_SOLVER_URL、WB_SOLVER_MAX_OUTPUT_TOKENS；调用方目前只取 settings['WB_SOLVER_MODEL_ID']（当前项目配置下是 'deepseek-v4.1-flash-workbuddy'）。
    第二项是 sources['WB_SOLVER_API_KEY']，即 llm.yaml 里 workbuddy_solver 所选模型的 api_key_env——一个环境变量名。
    llm.yaml 不存在抛 FileNotFoundError；角色选的模型不在 models 里抛 KeyError。
    """
    settings, sources = load_settings(repo_root / "envscaler/shared/llm.yaml")
    return settings, sources["WB_SOLVER_API_KEY"]
