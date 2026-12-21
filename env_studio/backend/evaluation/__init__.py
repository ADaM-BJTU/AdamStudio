"""评测中心的后端包：目录与题集、计划与批次、执行批次。

处在依赖方向的中间：上游是 main.py（挂载 center.router）和 assistant/agent.py（复用 catalog 的目录、center 的计划与历史）；下游只有 platform（project 接缝、领域错误），
  再经它到 env_interface。
三个模块：

- catalog.py：评测目录（分支清单与说明）、题集（评测发布的、当前题单、Studio 保存的）。
  不导入 FastAPI；
- center.py：/api/evaluations 下的路由——可选项、题集保存、生成计划、提交批次、历史与详情。
  规则都写成不依赖请求对象的普通函数（plan_for、build_plan、cases、limits）；
- worker.py：批次的执行子进程，由 center.submit 启动。

数据都在各评测的 output/ 下，位置由 env_interface.core.layout 声明：

    benchmarks/<评测>/output/
    ├── suites/<suite_id>.json                  Studio 保存的自定义题集
    └── batches/<batch_id>/                     一个批次
        ├── plan.json                           提交时核对的计划，执行期间只读
        ├── case-000.json …                     每道题的最新状态，执行时才出现
        ├── done.json                           全部结束时写入
        ├── stop                                请求停止时出现（空文件）
        ├── worker.log                          子进程的标准输出与错误
        └── branches/<branch_id>/               分支的冻结副本

本包不出现评测、执行框架或模型的名字：可选的框架、模型、预算、凭据环境变量名全部来自适配器的 run_profiles() 声明。
"""
