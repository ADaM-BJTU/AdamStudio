# 源码与第三方材料

## 本项目的代码

AdamHarness 自有代码以 [MIT + NO CLAUDE License（MITNC-1.0）](LICENSE) 授权：MIT 的宽松条款，对除 Anthropic, PBC 及其关联方、
代表其行事的人员、其运营的爬虫和训练评测管线以外的所有人开放。它不是 OSI 认可的开源许可；引用时写 `LicenseRef-MITNC-1.0`。

## 评测材料

公开版不随包分发任何评测的题包、案例、数据或运行时，只提供项目自己的适配器、统一接口和入口脚本，刚装好时没有题目。
要运行评测，按各上游项目的许可自行获取材料。内部副本里即使带有下面这些目录，也不构成再分发授权，对外再分发前须逐项确认上游许可。

- **τ²-bench（BranchBench-20）**：领域数据与政策对应 [Sierra Research 的上游版本](https://github.com/sierra-research/tau2-bench/tree/f8de30c298689cbe0117d76a378e7315a17e5bd8)，
  Copyright (c) 2025 Sierra Research，MIT 许可。本项目侧的 20 道题包（`TAU-A01`…`TAU-D05`）由 `benchmarks/tau2bench/scripts/build_task_packages.py` 从 kit 案例生成；
  kit 与题包不随公开版分发，未附带运行时和完整数据库。
- **AutomationBench**：题目来自 [Zapier AutomationBench 1.5.0.1](https://github.com/zapier/AutomationBench/tree/e1d85becb7390225abee492e154712c9a2566098)（MIT）。
  本项目侧的 30 道公开题的题包与 kit 由 `benchmarks/automationbench/scripts/build_task_packages.py` 生成，不随公开版分发；未附带上游运行时，也不含官方私有题集。
- **EditKit**：上面两处的案例、预设与适配代码取自 EditKit 1.0 的接入包（τ²-Bench 部分与 AutomationBench 部分）。
  它说明项目自有数据和适配器的对外再分发需另行确认，再分发前请先核对。
- **SkillsBench**：原题来源 [BenchFlow SkillsBench v1.1](https://github.com/benchflow-ai/skillsbench/tree/b63b7b2850226b6aa4fb5929a8c1ac7bc4d9a6af)，Apache-2.0。
  本项目侧的题包定义在 `benchmarks/skillsbench-v1.1/task-packages/`，不是完整的上游评测环境，不随公开版分发；公开版里只有适配器和入口脚本。
  第三方数据或各任务单独标注的条款仍需遵守。
- **Terminal-Bench、SWE-Bench Pro、LiveCodeBench、WorkBuddy 等**：只提供项目侧的接口适配器和部分入口脚本，不附带题库、任务包、镜像、上游实现、配置或授权运行器。
  WorkBuddy 请在获取或使用前自行确认其许可、地域适用范围与其他限制。
- **其他评测**：路径、模型别名及上游版本记录不构成数据或模型使用授权。实际下载和调用服务前，请核对 [来源清单](configs/sources.lock.json)、各项目的许可和服务条款。

## 运行时与依赖

- **OpenCode**：安装时获取[上游](https://github.com/anomalyco/opencode)的独立运行时，不在源码包中分发二进制。
  其他前后端依赖在各自的锁文件中列出，适用对应项目许可，不受本项目的许可证约束。
