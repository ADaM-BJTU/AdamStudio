"""Studio 托管的 OpenCode 服务：adam_* 工具的内部接口、服务的启动与看护、浏览器到服务的转发、服务内的调用。

处在依赖方向的中间：上游是 main.py（挂载 proxy 的路由器、在启动和退出时调用 process）和 workspace/explanation.py（题面解读经 client 向服务提问）；
下游是 assistant（agent.py 的 Draft、propose、recent）、evaluation 的目录与历史，以及 platform（project 接缝、领域错误）。

四个模块的分工：
- process.py：启动并看护 `opencode serve` 子进程，把 env_studio/opencode.json 的配置和它引用到的环境变量交给它；
- proxy.py：把浏览器对 /opencode/api/* 的请求转发给服务，只放行前端用得到的接口，并去掉响应里的凭据；
- client.py：服务进程自己向服务提问（题面解读）；
- tools.py：插件里 adam_* 工具的实现，通过一个只听回环地址的小接口提供给 .opencode/plugins/studio.ts；
- settings.py：助手的自动压缩设置（开关、余量、保留量），读写 env_studio/opencode.json 里的 compaction，保存后让服务重新加载。

Studio 不在这里认识任何评测、框架或模型：
  可执行文件的位置取自 harnesses.opencode 的声明，模型通道（provider、地址、模型、推理档位、默认模型）声明在 env_studio/opencode.json，
  agent 的提示词和权限写在项目根的 .opencode/agents/ 里。
"""
