"""题包工作台的后端包：浏览题包和分支、组合参数、预览与题面解读、接入评测。

处在依赖方向的中间：上游是 main.py（挂载各路由器）和 assistant/agent.py（复用 packages.require_package 与 sources.candidates）；
下游是 platform（project 接缝、领域错误），题面解读还经 opencode/client.py 向 Studio 托管的 OpenCode 服务提问。
对外是三个路由器：

- packages.py：/api/packages、/api/branches、/api/traces、/api/compose、/api/preview，题包工作台的数据来源；
- explanation.py：/api/preview/explanation，把公开题面和题包清单拼成材料，由托管的 OpenCode 服务里的 preview agent 解释成中文；
- sources.py：/api/connections，把项目里尚未注册的评测目录接入进来。

本包不认识任何评测：题包、分支、轨迹都经 project.api 按评测标识取，可调参数来自题包自己的 manifest。
"""
