# 实施目标

采用 SkillsBench 的设计分工：公共框架提供查询、创建完整分支、验收和运行；每个题目提供原题基线、条件清单、分支修改与评分联动。

- 所有新增实现位于 Terminal-Bench 2.1 的 task-packages/。
- 临时接口由 TaskPackageService 提供 describe、materialize、acceptance 和 run，CLI 的 create 对应 materialize。各任务继承 TaskPackage，EvaluationRunner 负责后台评测。
- 首个任务包 multi-source-data-merger，支持原题、可重复生成的数据、起点/参数/终点分类及完整任务目录。
- 统一页面支持多任务包、人工选参、研究问题和对照关系、验收、模型配置、启动、实时 ACP 轨迹及结果。
- 训练 Agent 可调用相同 Python、CLI 或 HTTP 接口。
- 完成生成器与评分器验收、前端操作验证、原题与生成分支各一次实际评测，记录全部结果。
