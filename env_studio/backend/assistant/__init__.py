"""adam 助手的领域规则：草稿的校验，以及参数修改和操作意图怎样变成待确认的卡片。

处在依赖方向的中间：上游是 opencode/tools.py（模型调用的 adam_* 工具经它使用这里的规则）；
下游是 evaluation（catalog 的目录、center 的计划与历史）、workspace（packages.require_package、sources.candidates）和 platform（project、errors）。

对话、流式输出和工具调用由 Studio 托管的 OpenCode 服务完成（opencode/ 包和项目根的 .opencode/），本包没有自己的路由。

- agent.py：DraftRequest / Draft（当前草稿及其校验规则）、propose()（把操作意图变成提议卡片）、recent()（最近批次的成绩摘要）。

助手只产出"待确认的提议"（参数修改 patch，或 create、evaluate、suite、connect、results 几种卡片），
  用户在 Studio 里确认之后才由前端去调相应的接口；本包自己不写分支、不提交评测。
"""
