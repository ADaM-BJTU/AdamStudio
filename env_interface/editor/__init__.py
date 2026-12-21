"""参数编辑器：确定性校验单组参数或 AI/人工给出的方案列表。
只按清单里声明的规则判断，不调用模型。

对外三个函数，都在 compose.py 里：compose（单组参数的补全、校验、按四层归类）、load_variants（读方案列表）、validate_plan（逐条校验方案）。
上游是 registry.EnvInterface、core.branch_service.BranchService 和 __main__.py。
"""
from .compose import compose, load_variants, validate_plan

__all__ = ["compose", "load_variants", "validate_plan"]
