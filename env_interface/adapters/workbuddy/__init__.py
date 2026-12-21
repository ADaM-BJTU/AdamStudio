"""WorkBuddy 评测适配器子包的导出表。

registry 按模块名 env_interface.adapters.workbuddy 导入本包，取 WorkBuddyAdapter 登记进统一接口；题包的 task.py 则写
from env_interface.adapters.workbuddy import WorkBuddyTask 来定义自己的任务类。除了 registry 和题包，env_studio 与
env_interface 的其他部分都不直接导入这里的名字，统一经过 registry.api。

__all__ 按字母序列出对外可用的 14 个名字，按来源分成五组：
- adapter：WorkBuddyAdapter，统一接口的实现；
- service：WorkBuddyService、WorkBuddyTask、DefaultWorkBuddyTask，分支服务和题包基类；
- spec：LinkedMutation、WorkBuddyDimension、WorkBuddyTaskSpec，清单模型；
- layers：WorkBuddyLayerContext 和四个装配层；
- converter：convert_interface、load_interface_yaml，旧格式 interface.yaml 的转换。
"""
from .adapter import WorkBuddyAdapter
from .converter import convert_interface, load_interface_yaml
from .layers import (
    WorkBuddyAgentLayer,
    WorkBuddyFeedbackLayer,
    WorkBuddyInitialStateLayer,
    WorkBuddyInteractionLayer,
    WorkBuddyLayerContext,
)
from .service import DefaultWorkBuddyTask, WorkBuddyService, WorkBuddyTask
from .spec import LinkedMutation, WorkBuddyDimension, WorkBuddyTaskSpec

__all__ = [
    "DefaultWorkBuddyTask",
    "LinkedMutation",
    "WorkBuddyAdapter",
    "WorkBuddyAgentLayer",
    "WorkBuddyDimension",
    "WorkBuddyFeedbackLayer",
    "WorkBuddyInitialStateLayer",
    "WorkBuddyInteractionLayer",
    "WorkBuddyLayerContext",
    "WorkBuddyService",
    "WorkBuddyTask",
    "WorkBuddyTaskSpec",
    "convert_interface",
    "load_interface_yaml",
]
