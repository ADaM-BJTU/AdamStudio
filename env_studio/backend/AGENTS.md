# Env Studio 后端约定

Studio 是评测的驾驶舱：浏览题包、编辑分支、规划并提交评测、回收结果。它只通过 `env_interface` 访问评测，自身不认识任何评测、执行框架或模型的名字。

## 分层

依赖只能向左：`main → opencode.tools → assistant → evaluation → workspace → opencode.client → platform → env_interface`。
`opencode.process` 和 `opencode.proxy` 只被 `main` 与 `opencode.client` 使用，只依赖 `platform`。

```text
env_studio/backend/
├── main.py          # 应用装配：路由、访问控制、错误到状态码的映射、静态资源；启动和退出时拉起、结束 OpenCode 服务
├── platform/        # 底座：项目接缝、领域错误
│   ├── project.py   #   api、ROOT、CACHE、harnesses()、adapters()、suite_files()——访问项目的唯一入口
│   ├── errors.py    #   StudioError 及带状态码的子类
│   ├── keep.py      #   一份记在磁盘上的 JSON 数据（cache/env-studio/ 下的一个文件），给下面几份界面数据用
│   └── updates.py    #   原地更新与重启：检查 GitHub Release、带着本地改动切换到正式标签、按新代码重新构建、在原进程里重启
├── workspace/       # 题包工作台：任务、分支、预览与题面解释、接入评测
│   ├── packages.py
│   ├── explanation.py
│   ├── sources.py    #   接入项目内的评测：候选目录、标准文本题的检查与登记、接入进度（readiness）
│   ├── drafts.py     #   题包的草稿：一道题一份快照，打开题包时取、每次提交时写
│   ├── updates.py    #   更新中心的接口 /api/updates：检查、下载、切换、重启的进度
│   └── stars.py      #   题目的星标
├── evaluation/      # 评测中心：目录与题集、计划与批次、执行批次
│   ├── catalog.py
│   ├── center.py
│   └── worker.py    #   批次子进程入口
├── assistant/       # adam 助手的领域规则：草稿校验、提议卡片、批次的历史与进度、停止卡片、评测通知
│   ├── agent.py
│   ├── watch.py     #   盯着已启动的批次，往助手的对话里发"已启动、已过半、已结束"的通知
│   ├── cards.py     #   对话里确认卡片的处理结果，按工具调用的编号记
│   └── panel.py     #   助手面板的权限模式、对话的"已看过"
├── opencode/        # Studio 托管的 OpenCode 服务（模型通道）
│   ├── process.py   #   启动并看护 `opencode serve`，把 env_studio/opencode.json 的配置交给它
│   ├── proxy.py     #   /opencode/api/* 的转发：放行名单、去掉凭据、事件流透传、后台任务接口、新会话沿用的模型
│   ├── settings.py  #   助手的设置：读出和保存 env_studio/opencode.json 里的自动压缩和模型的上下文窗口，记住用户上次选的模型
│   ├── channels.py  #   直连不通、要经代理的模型通道：在本机起一个转发入口，服务经它、再经代理请求接口
│   ├── connect.py   #   /connect 页面：给助手连接模型服务（登录授权、API Key、自定义接口）、开关联网检索，接口在 /api/connect
│   ├── client.py    #   服务进程向服务提问（题面解读）
│   └── tools.py     #   adam_* 工具的实现与内部接口（项目级插件的回调入口）
└── tests/           # 本地测试，不进 git
```

对话、流式输出、停止、回退、权限确认、子代理都是 OpenCode 服务自己的能力，Studio 不重新实现：前端经 `proxy.py` 直接使用它，对话历史存在服务的会话库里。
权限由三处规则叠加，后写的优先：agent 文件里的规则；会话上的规则，前端建会话时带上——逐项确认是 studio agent 声明的规则里从第一条要问或禁止的起的全部（`features/conversation.ts` 的 `confirmRules()` 运行时读取；之后的放行规则是例外，例：读 `.env.example`），完全访问是一条 `* → allow`；
  以及用户点"总是允许"后服务替整个项目记住的规则（`GET /api/permission/saved`；面板上不再列出这些规则，撤销走 `DELETE /api/permission/saved/<id>`）。
会话规则会传给这个会话派出的子代理，所以逐项确认下子代理执行命令、改文件之前同样要确认；改规则只改 `.opencode/agents/`，不改前端。
密钥不受以上规则影响：项目级插件在全部规则算完之后改判（`plugins/studio.ts` 的 `refusal`，"完全访问"下也一样）。
  用 read、grep、edit、write 碰含密钥的 `.env` 一律拒绝（路径在资源或 `metadata.path` 里，`.env.example` 不算）；
  执行命令时把环境变量打印出来（`env`、`printenv`、读 `/proc/<pid>/environ`、内联代码读 `os.environ`）、展开或按名字读密钥变量（`$EXA_API_KEY`、`os.environ["EXA_API_KEY"]`）、
  经命令读 `.env`（`cat .env`、`source .env`）也拒绝；只看属性（`ls -la .env`）和在 `.env` 文件之间复制（`cp .env.example .env`）不受影响。
  这几条只认最常见的写法，拦的是顺手把密钥打印出来的路，不是沙箱。shell 的资源是 OpenCode 拆好的一条条简单命令，插件逐条判断，不自己拆命令。
模型的通道还有两份配置在仓库根的 `.opencode/`（属于 OpenCode 的项目级配置，不在这个目录）：`agents/studio.md`、`agents/preview.md` 是两个 agent 的提示词与权限，`plugins/studio.ts` 把 `tools.py` 的工具提供给模型并注入"当前环境"。
`agents/studio.md` 的"等待""联网"两节规定助手怎么对待慢的事情：长命令放后台、结束时会自动通知它，`sleep` 不超过 30 秒；下载之前先测直连、代理、国内权威镜像三条线路的速度，请用户选，卡住时先问用户。这两节只是给模型的规则，没有代码兜底。
助手分两种模式，由面板标题栏切换（目录窄栏的加号直接进总览并发出接入评测的提问），记在浏览器里，并随每条消息写在 `metadata.studio` 上：本题模式带当前题包的草稿，会话按题包区分；
  总览模式只带模式标记（`overview`）和评测中心当前的请求，会话不属于任何题包；接入和搭建评测也在这个模式里做，不另设模式。
`opencode/tools.py` 按这份 metadata 决定工具怎么拿到题包：本题模式下题目固定是当前题包，工具不接受指定题目的参数；不带题目的总览模式下，只读的查题工具（`get_task`、`get_parameters`、`list_branches`）必须在参数里给出 benchmark 和 task_id，
  改草稿、建分支的工具只在本题模式可用；项目级插件（`.opencode/plugins/studio.ts`）在总览模式下把它们从模型的工具表里去掉，并把"当前环境"换成概览：全部评测、执行框架和 `benchmarks/` 下还没接入的目录（`tools.py` 的 `_overview_text`）。
  以前另有过"构建"模式：旧页面发来的构建标记（`build`）也按总览处理（`tools.py` 的 `_no_task`），服务里存着的旧会话照常能接着聊。
评测的整个生命周期在两种模式下都能做，都不需要题目：`get_evaluation_options` 查可选项，`prepare_evaluation`（带题集、框架、模型、范围、预算）留确认卡，
  `list_runs` 看历史和进度，`get_results` 看一个批次的成绩，`get_trajectory` 按批次读一次试次的完整轨迹，`stop_evaluation` 留停止确认卡。
  `get_evaluation_options` 结果里的 `current` 是评测中心里这一批的选题（评测中心的请求随消息带来，见 `propose()`）：用户在题单卡上确认过的调整不落盘，只体现在这里；
  `suites` 里的"当前题单"是空壳，它的题数跟着 `current`，没有选题时 `current` 是 None。
  批次的详情和历史由 `assistant/agent.py` 的 `summary()`、`runs()` 整理成给模型看的样子，工具层只做参数检查。
  轨迹由适配器的 `trial_transcript()` 读成句子序列，`agent.transcript()` 洗成分页的纯文字（题目、思考、回复、调用、结果各带标记，长的内容截断并注明省略了多少），`get_trajectory` 按 `from`、`count`、`clip` 翻页；评测没有整轨时才退回 `trial_tools()` 的工具名序列。
写给模型的文字改的时候一起看三处：工具的说明和每个参数的说明在 `.opencode/plugins/studio.ts`，参数用 `described` 带一句说明，模型只看得到说明、看不到代码注释；
  工具报错的原因在各工具和 `assistant/agent.py` 的 `propose()` 里，写成"照着改参数就能过"的说法，例：`tasks` 里写了分支编号时列出它，并说明要写题号；
  每次请求注入的"当前环境"在 `opencode/tools.py` 的 `context()`。
`agents/*.md` 和 `plugins/studio.ts` 改完即生效（托管服务自己重新加载，不用重启 Studio）；后端 Python 的改动才要重启（更新中心的「重启 Studio」，见 `platform/updates.py`）。
- 更新中心（`platform/updates.py`，接口在 `workspace/updates.py`）：版本只认 HEAD 上的正式标签，发行说明读 GitHub Release；下载只新增标签，确认后才切换工作区。
  本地改动不拦更新（`survey` 先看能不能带，`switch` 再切）：未跟踪的文件（例：Adam 装的评测）和没被新版动过的修改原样留着；
  新版也动过的文件先收进 `git stash`，切过去再放回来，由 Git 做三方合并；当前提交之上的本地提交用 cherry-pick 接到新版之上。
  合不上的才拒绝并列出文件（同一处改得不一样、新版要写入的文件本地已经有一份），切换中途失败退回原样（`_rollback`）。
  切换之后 `rebuild()` 按新代码重新构建、`check()` 自检，`restart()` 在原进程里重启。
  读 GitHub Release 的认证按顺序取（`_github`）：装了 gh 就用本机的 GitHub 登录；没有 gh 就沿用 git 访问 GitHub 的凭据（`_credential`，问的是 git 的凭据助手），
  两样都没有时匿名访问，私有仓库这时读不到。私有仓库的机器只要 `git fetch origin` 不用输密码能成功，更新中心就读得到发布信息；
  后端从不让 git 向用户询问，令牌只放进发给 api.github.com 的请求头，不进日志和错误消息。

## 规则

- 数据一律存在服务器上，浏览器只留界面位置和渲染这类状态。原来自前端记在浏览器里的几份由这里记，各是一个 JSON 文件（不进 Git），读一次留在内存、写是原子替换：
  题包草稿 `cache/env-studio/drafts/<评测>/<题号>.json`（`workspace/drafts.py`）、星标 `stars.json`（`workspace/stars.py`）、
  权限模式 `access.json` 和"已看过" `seen.json`（`assistant/panel.py`）、卡片的处理结果 `cards.json`（`assistant/cards.py`）。
  新增这类数据时照这个样子写：用 `platform/keep.py` 的 Keep（或者像草稿那样一道题一个文件），别让前端再往 localStorage 里记。
- 接入评测的进度（`workspace/sources.py` 的 `readiness()`）：`platform.project.adapters()` 列出源码里声明的全部适配器及它是不是随包发布的内置评测，再和 Studio 当前加载的评测对照，
  写好了却加载不了的原因取自 `platform.project.adapter_failures()`，写进待办；所以"还差哪一步"助手自己也判断得出来。
  适配器放进 `env_interface/adapters/` 就算登记，不用改 `env_interface/registry.py`；它由 `env_interface.registry` 按磁盘上的适配器加载（读评测清单时同步），接入一个评测不用重启 Studio，助手自查到待办清空就完成了。
  热加载的只有适配器子包：它依赖的 `env_interface/core`、`tools/` 里已有的模块在后端只在启动时导入一次，改了那些仍然要重启 Studio；
  给适配器新添的共用函数放进新的小模块，适配器才读得到，否则热加载会报 `ImportError`、这个评测在 Studio 里加载不了。
  `readiness()` 自己仍然只读评测目录、不运行其中的脚本；只是读评测清单时，刚放进去的适配器会被导入。
  待办里还有效率指标：适配器自己声明了执行框架和模型时，框架要有采集器（`tools/metrics.py` 里内置的，或 `tools/collectors/` 下的文件，标识先经 `harness_key()` 归一，`tools.metrics.has_collector()` 查），
  模型要有单价（`configs/pricing.yaml`，本机的 `configs/pricing.local.yaml` 叠在它上面），缺哪个列哪项；`tools/collectors/` 里加载不了的文件由 `tools.metrics.collector_problems()` 报出来，也列进待办。
  接入不改任何随版本更新的公共文件（`env_interface/registry.py`、`tools/metrics.py`、`configs/pricing.yaml`），本地改过它们更新时会被拦下。
  沿用评测配置的原生框架不查，它实际用哪个框架、哪个模型要到运行时才知道。
  待办的最后是评测中心这一段（`_evaluation`）：评测中心只能评分支、按题集成批提交，所以适配器声明了 run 的评测要看每道题有没有分支（`api.list_branches()`）、
  有没有一套现成的题集（`api.suites()` 发布的，或 `platform.project.suite_files()` 列出的另存题集，位置由 `env_interface.core.layout` 声明）。
  两样齐了待办才清空，也就是打开评测中心就能直接评；做法写在 `.opencode/skills/connect-benchmark` 的「能在评测中心跑」。
  有运行声明的评测还会看本机设置：缺了评测运行要用的项（容器网关、代理、网段）时，待办里列出缺的键和不填的后果，请用户去 `configs/machine.toml` 里填。
- 地址、代理和网段只有一份，在仓库根的 `configs/machine.toml`（不进 Git），由 `tools/machine_config.py` 读取；Studio 的源码和配置里不写任何地址，只报缺什么、不报值：
  - `readiness()` 返回里的 `machine`（`_machine()`）是这个文件在不在、哪些项没填，键和不填的后果都登记在 `tools/machine_config.py`；
  - 总览模式"当前环境"的最后一行（`opencode/tools.py` 的 `_overview_text()`）写本机设置齐全，还是缺哪几项；
  - 自检 `scripts/studio_doctor.py` 的 `check_machine()` 同样只打印项名和后果。
  缺了就请用户按 `configs/machine.example.toml` 去填，助手不替用户猜地址，也不把真实地址写进要提交的文件。
- 代码里不出现评测名、框架名、模型名和评测专属路径。可选项一律来自适配器的声明（`run_profiles()`、`suites()`、`guides()`、`trace_layout`），接入新评测或框架不需要改这里。
- 访问项目只经 `platform.project`；测试替换这一个接缝，不依赖磁盘上的真实数据。
- 规则写成不依赖请求对象的普通函数（`plan_for`、`catalog()`、`execute()` 等），测试直接调用；路由函数只负责接参数。
- 路由不抛 `HTTPException`。失败抛 `platform.errors` 里的领域错误，由 `main.py` 统一映射：`ValueError` 400、`NotFound` 404、`Conflict` 409、`Invalid` 422、`BadReply` 502、`ModelUnavailable` 503、`ModelTimeout` 504。
- `platform/`、`evaluation/catalog.py`、`evaluation/worker.py`、`opencode/tools.py` 里不写 FastAPI 的东西（不导入 `Request`、不抛 `HTTPException`）：它们同时在服务之外的地方运行（批次的子进程、Studio 自己起的内部接口）。它们的依赖链会间接加载 FastAPI，但那里不使用它。
- 返回浏览器的错误只带可读的原因，不带堆栈。批次子进程的堆栈写进该批次目录的 `worker.log`；服务进程里的堆栈走 ASGI 服务器的标准错误。
- 评测、模型和框架的凭据只从进程环境读取；响应、计划和日志里不出现凭据值。
  OpenCode 的 `/api/model`、`/api/agent` 响应里带着解析后的 apiKey，`proxy.py` 转发前删掉；直接返回配置和凭据的接口（`/api/provider`、`/api/config`）不在放行名单里。
  连接页（`opencode/connect.py`）自己去问助手服务的 `/api/credential`，那个接口会返回凭据的明文：它只按编号删凭据，响应里只带标签，绝不转发给浏览器。
  运行时面板里的后台任务用的接口按方法放行（`proxy.py` 的 `EXTRA`）：读任务列表（`GET experimental/job`）、读后台命令的输出（`GET shell/{id}/output`）、停止一条后台命令（`DELETE shell/{id}`）；直接执行命令的写法不放行。
- 产物位置由 `env_interface.core.layout` 声明：批次在各评测的 `output/batches/`，自定义题集在其 `output/suites/`；Studio 自己只在 `cache/env-studio/` 存缓存、锁、它托管的 OpenCode 服务的 HOME 和用户上次选的模型（`assistant.json`）。
- `opencode/process.py` 启动 OpenCode 时，二进制位置取自 `harnesses.opencode` 的声明，不在这里写死。
- 执行框架的清单也不写死：`platform.project.harnesses()` 读 `harnesses` 的登记（标识、显示名），`evaluation/catalog.py` 的 `harnesses()` 再并上各评测的声明里出现、但没有登记的框架；助手的 `adam_list_harnesses` 和总览模式的"当前环境"都从这里取。
- adam 助手的模型通道只声明在 `env_studio/opencode.json`：provider、接口地址、模型、推理档位和默认模型（`model`，形如 `<provider>/<模型>#<档位>`）。
  凭据不写在文件里，用 `{env:变量名}` 引用；启动时只把引用到的变量从 `.env` 交给服务进程，缺少哪个就报错，消息里只有变量名。
  换模型、加档位、改默认档位都只改这个文件，代码里没有兜底。
- `/connect` 是工作台之外的一个独立路径，给助手连接模型服务（前端 `features/Connect.tsx`，后端 `opencode/connect.py`，接口前缀 `/api/connect`；
  `main.py` 对 `/connect` 返回前端的入口页面，不缓存）。三种方式最后都落到 `env_studio/opencode.json`：
  - 内置服务：清单读自助手服务的 `GET /api/integration`，代码里不写任何服务商和模型的名字。用登录授权（OAuth）或 API Key 连接，服务的 id 记进 `enabled_providers`；
    API Key 方式再写 `provider.<id>.options.apiKey = "{env:变量名}"`，密钥写进 `.env`（一行 `ADAM_<名字>_API_KEY='…'`，其余的行不动）。
    这种方式多出来的表单字段（例：资源名）按字段名写进同一个 `options`。
  - 自定义接口：`provider.<名字>` 下写 npm 包、接口地址、凭据的引用和选中模型的声明。npm 包由页面选的接口协议决定（`connect.py` 的 `PACKAGES`）：
    Chat Completions 是 `@ai-sdk/openai-compatible`，Responses API 是 `@ai-sdk/openai`；助手服务按包决定请求 `/chat/completions` 还是 `/responses`，两种都是它原生支持的。
    模型名字里的斜杠等字符在键里换成短横线，接口认的名字写在 `id`。
  - 选好的模型写进 `model`，并记为用户上次的选择（`settings.remember`），新开的对话立即用上，不用重启服务；连接和移除要重启服务，有对话在执行时回 409。
  两类通道对模型声明的规定不同（`process.declares`）：写了 npm 包或接口地址的通道要逐个声明模型，接口是自定义的，服务不知道它有哪些；
  服务内置的服务启用着就算有，模型清单随服务本身来。所以默认模型、上次的选择和上下文窗口都认没声明的模型（`settings.window` 给它补一条只写着窗口的声明）。
  登录授权由助手服务自己去连授权服务器，这段时间它按登录模式启动（`Host.ensure(with_proxy=True)`，带着 Studio 的代理，回环地址除外），登录一结束就改回普通模式。
    后台线程盯着每一次尝试（`connect.py` 的 `_watch`），页面被关掉也会收尾；登录没有成功时，这次发起才写进启用清单的服务会被撤掉。
  登录授权的令牌存在助手服务自己的数据目录里，Studio 不经手。
- 新会话用哪个模型：用户在对话里选过就用上一次选的（含推理档位），没选过才用配置里的默认模型；上下文窗口跟着模型走，不用另记。
  选择记在 `cache/env-studio/assistant.json`（`settings.remember`，不进 Git）：`proxy.py` 转发改会话模型的请求（`POST session/{id}/model`）成功后记下来，
  新建会话时补进请求（`with_default_model`）；配置里已经没有这个模型时回到默认模型。
- 助手执行的命令可以用的代理以 `STUDIO_PROXY` 交给服务（`process.proxy()`，取 Studio 启动环境里的 `HTTPS_PROXY`）。
  助手下载前用它测线路，再请用户选，规则在 `.opencode/agents/studio.md` 的"联网"一节；不直接传 `HTTPS_PROXY`，那样服务自己的模型请求也会走代理。
- 助手联网也声明在同一个文件里，密钥同样只是 `.env` 里的一个变量，经 `{env:变量名}` 交给服务：`mcp.servers` 登记 Exa 的 MCP 服务，网址上用 `tools` 只开搜索和读网页两个工具，密钥放在请求头里。
  这一项不让手写：服务的声明在 `process.WEB`，由 `/connect` 页面的"联网检索"开关（`POST /api/connect/web`，`connect.py` 的 `web()`）登记和拿掉，每次开启都按声明原样重写；
  密钥写进 `.env` 的 `EXA_API_KEY`（`process.WEB_VARIABLE`），页面填了新密钥时先向 Exa 发一次搜索验证它（`_check_web`）：Exa 连上和列出工具都不查密钥，只有真搜一次才回 401。
  `GET /api/connect` 的 `web` 是它的状态：登记了没有、密钥在 `.env` 里还是只在启动 Studio 的环境里、助手服务报告的连接情况和失败原因（`_web_status`，问服务的 `GET /api/mcp`）。
  连接情况只说明够得着 Exa，不说明密钥对不对。`studio_doctor.py` 没看到这一项时提示一句（可选项）。
  联网只用这两个工具：OpenCode 内置的 `websearch`、`webfetch` 和它们等价，而内置搜索有次数限制，所以 `.opencode/plugins/studio.ts` 在每次请求模型之前把这两个从工具清单里删掉。
  在插件里删而不用 deny 规则，是因为会话选了"完全访问"时排在最后的 `* → allow` 会盖掉规则里的 deny。
  MCP 工具的权限规则按工具名匹配（`.opencode/agents/studio.md` 里 `exa_*` 是先确认），前端确认卡上的中文名也是；给这个服务改名时两处一起改，否则改名后的工具在逐项确认模式下不再询问。
- 助手的上下文设置写在 `env_studio/opencode.json` 里，`opencode/settings.py` 负责读写：
  自动压缩的三项（开关、窗口里留多少余量、压缩时保留多少最近的对话）在 `compaction` 里（`GET`、`POST /api/assistant/compaction`）；
  每个模型的上下文窗口在它自己的声明里（`provider.<名字>.models.<模型>.limit.context`，`POST /api/assistant/context`），服务判断要不要压缩、上下文用了多少都按它算。
  配置是启动时交给服务的，所以保存之后让服务重启（下一次请求时它带着新配置起来）；有对话在执行或等待确认时不保存（`Host.busy()`），因为重启会打断它。
  这个文件也是 Studio 唯一会自己改写的配置：只改点名的那一项，其余内容不变（`settings.py` 的 `write` 只写文件，`store` 写完再让服务重启；`connect.py` 保存和移除服务也经它们写）。
  服务里还开着两项实验开关（`experimental`）：`todo` 是给模型用的 `todowrite`（前端据此画计划卡），`shell_timeout_background` 是前台命令超时后转去后台、不直接杀掉。
- 评测通知（`assistant/watch.py`）：批次启动后前端调 `POST /api/assistant/watch` 登记一条监视（哪个对话盯哪个批次），Studio 的后台循环每 10 秒读一次批次状态，
  在已启动、已过半、已结束三个时刻经 `opencode/client.py` 的 `notify()` 往那个对话发一条带【评测通知】的消息，助手据此向用户报告。
  通知沿用对话最近一条用户消息的 `metadata.studio`（助手还在原来的模式里）再加 `notice`；对话在执行时排队到它之后。监视记在 `cache/env-studio/watches.json`，Studio 重启后接着盯。
- OpenCode 能配置的东西不在代码里另写一份：
  推理档位只声明在 `env_studio/opencode.json`，前端运行时从服务的模型列表读取；
  agent 的提示词和权限写在 `.opencode/agents/`；对话历史由服务的会话库保存，Studio 不设条数上限，也不在浏览器里另存一份。
- Studio 自己发起的模型调用只有题面解读一处（`opencode/client.py`）：用 preview agent，材料在 `workspace/explanation.py` 里拼，只给题包清单和公开题面。
- 插件里多选一的参数写成 `Schema.Union([Schema.Literal("a"), Schema.Literal("b")])`：OpenCode 运行时的 effect 里 `Schema.Literal("a", "b")` 只认第一个值，模型传第二个值会被参数校验拒掉。
- 给模型的工具原因（`opencode/tools.py`）只有两类原样透出：`ToolError` 和领域错误；其它异常换成一句笼统的话，它们的消息可能带着磁盘路径或评测内部的细节。

## 本地测试

在仓库根目录运行（各层是命名空间包，`unittest discover` 找不到）：

```bash
env_studio/.venv/bin/python -B -m unittest \
  env_studio.backend.tests.test_evaluation env_studio.backend.tests.test_workflows \
  env_studio.backend.tests.test_preview_explanation env_studio.backend.tests.test_opencode \
  env_studio.backend.tests.test_settings env_studio.backend.tests.test_declared env_studio.backend.tests.test_watch
```

`test_declared` 最后一条是门禁：后端源码和前端 `src/` 里出现任何已登记的评测名、框架名或模型名即失败，只有纯展示的文件可以列入例外。
其余测试都不启动真实的 OpenCode 进程：`test_opencode`、`test_settings`、`test_watch` 用小替身代替服务，`test_workflows` 用临时目录里的样例评测。
