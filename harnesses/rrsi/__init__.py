"""RRSI · Terminus-2 执行框架包。
本文件没有包级接口，内容都在两个模块里：

- profile.py：声明 PROFILE；已审核 Git 快照的登记与解析（fingerprint / register / resolve / versions）和模型通道（model）。
  登记表 registry/ 的目录结构和一份真实的 revision.json 见 profile.py 的模块说明。
- launch.py：在 Terminal-Bench 上启动所需的宿主机智能体配置（agent_config）。
"""
