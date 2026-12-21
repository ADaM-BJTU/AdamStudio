"""Studio 的底座包：项目接缝和领域错误。

处在依赖方向的最左端（main → opencode.tools → assistant → evaluation → workspace → opencode.client → platform → env_interface）。
下游只有 env_interface 和项目共用的 tools/、harnesses/、src/baseline；上游是 workspace、evaluation、assistant、opencode 各层，
  以及在服务进程之外运行的批次执行进程（evaluation/worker.py）。
两个模块的分工：

- project：api、ROOT、CACHE，访问项目其余部分的唯一入口；
- errors：StudioError 及带 HTTP 状态码的子类，各层只抛这些，到状态码的映射只在 main.py 做一次。

本包不出现评测、执行框架或模型的名字：模型通道（Studio 托管的 OpenCode 服务）在 opencode/ 里，
  它的配置在 env_studio/opencode.json，可执行文件的位置来自 harnesses.opencode 的声明。
"""
