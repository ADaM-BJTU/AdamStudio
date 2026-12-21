# Env Studio 前端约定

- 数据一律存在服务器上，浏览器只留界面位置和渲染这类状态：本题还是总览（`studio:mode:v1`）、每个范围上次打开的对话（`studio:chat:v2:*`）、上次打开的题包（`studio:recent`）、助手面板的宽度。
  其余都在后端：卡片的处理结果（`assistant/cards.py`，键是那次工具调用的编号）、题包草稿（`workspace/drafts.py`，一道题一份）、题目的星标（`workspace/stars.py`）、
  助手的权限模式和对话的"已看过"（`assistant/panel.py`）。
  以前记在浏览器里的那几份，第一次用到时自动搬到服务器（卡片在 `Assistant.tsx` 的 `migrateCards`，草稿在 `draftStore.ts` 的 `createDraft`，其余在各自读取的地方），搬完删掉浏览器里的键。
  换一个浏览器打开，看到的是同一份数据：同一段对话里确认过的卡片不会再让人确认一次，同一道题的草稿、收藏、权限开关也都还在。
- 默认只设计、维护和测试桌面端。除非用户明确要求，不做手机端适配、样式维护或回归测试。
- 助手面板（`src/features/Assistant.tsx`）分"本题""总览"两种模式，由外层组件持有并记在浏览器里（`studio:mode:v1`）；切换时整块面板重新挂载，每种模式各有各的会话列表和输入框。
  会话存在模型服务里，浏览器只记着每个范围上次打开的会话编号（`features/conversation.ts` 的 `useSessions`）：本题模式按题包区分，总览模式的会话不属于任何题包（范围就是模式标记，`modeOf` 在范围和模式之间换算）。
  以前还有过"构建"模式，已经并进总览：服务里带着旧标记的会话算在总览名下（`conversation.ts` 的 `FORMER_BUILD`、`scopeOf`），浏览器里它留下的键在 `Assistant.tsx` 加载时清掉。
- 目录窄栏的加号是"接入新评测"的入口，写工作区里的一次性请求（`stores/workspace.ts` 的 `startConnect`）：外壳把助手切到总览，总览的面板挂载后新开一段对话、发出那句提问（`Assistant.tsx` 的 `connecting`），发完清掉。
  接入不针对某道题，所以不另设模式：助手要做什么由第一句话说明，总览的"当前环境"里本来就有还没接入的目录。
- 面板宽度由用户拖动左边缘的把手决定，记在浏览器里（`features/assistantWidth.ts`）；双击把手恢复默认。
  回答里的表格以面板宽度为限（`studio.css` 的 `.formatted-text`）：放不下时格子里的字换行，列多到每列都收到最窄才横向滚动。
- 回复正文之前的时间线（`conversation.ts` 的 `blocksOf`）：每条助手消息先列它的思考过程、再列它调用的工具，按消息的先后排成"思考、工具、思考、工具……"。
  不要把一轮里的思考过程汇总后放到工具调用后面：那样读起来思考永远在最后一步的下面。正在输出的一步默认展开、写着"思考中"，这一步结束后收起（`Assistant.tsx` 里 `open={block.live}`）。
- 面板的"执行中"取自会话信息里的 busy、idle 时刻（`useConversation` 的 `busy`），只在对话重读时刷新：所以执行开始、结束、被打断和会话状态变化的事件都要触发重读。
  漏掉"执行被打断"（`session.execution.interrupted`）时，点停止之后面板会一直显示"正在分析"。点停止后服务回 `interrupted: false` 说明界面状态是旧的，直接重读（`Assistant.tsx` 的 `stop`）。
- 引导（`Assistant.tsx` 的 `inbox`）：助手执行时发出去的话带 `delivery: 'steer'`，服务在下一步的边界把它插进对话，这一轮不会被打断。
  送达之前它画成一条可以撤销的待发送消息（撤销是 `DELETE session/<编号>/inbox/<消息编号>`），出现在对话里之后从列表里去掉。没有排队功能。
- 目录自动跟上服务端（`App.tsx`）：页面可见时每 10 秒对一次可以运行的评测清单（`GET evaluations/benchmarks`），和上一次不一样就加一 `catalogRevision`（`stores/workspace.ts` 的 `refreshCatalog`），
  左边目录和评测中心因此重取。例：助手接入了一个新评测，登记之后 Studio 自己加载它，10 秒内目录里就多出这个评测，不用刷新页面。
  新建分支、在卡片上接入评测仍直接调 `refreshCatalog`。"运行时"面板的题包标题也按 `catalogRevision` 重读（`features/Runtime.tsx` 的 `titles`）。
- 光球（`features/EnergyOrb.tsx`）同一时刻只动一颗，而且要在看得见的位置：等待回复的提示条（底部的"adam助手正在分析"）显示时，光球在提示条里，回复开头只留出同样大小的空位，标题不左右跳（`Assistant.tsx` 的 `waiting` 和 `yields`）。
  提示条不显示时（文字正在输出、停在确认卡上、这一轮结束）光球回到回复开头。长回复时回复开头早被滚出视野，所以不能反过来留在开头。提示条的光球单独一个 layoutId，不和回复开头的共用。
- 标题栏的"运行时"按钮（`features/Runtime.tsx`）打开跨全部助手的面板，角标是需要留意的对话数：
  上半部分是对话——正在运行的，和运行结束但用户还没看过回复的（`conversation.ts` 的 `runtimeOf`，以会话最近一次执行结束的时刻和服务器上记下的"已看过"时刻比较，`conversation.ts` 的 `loadSeen` 取回副本）；
  点一段对话直接跳过去（切到它所属的题目和模式，见 `Assistant.tsx` 的 `jumpTo`），点"忽略"只是不再提醒，对话仍留在所属助手的会话历史里。
  下半部分是后台任务（子代理、后台命令，`features/BackgroundTasks.tsx` 的 `JobList`），可以停止；数据来自模型服务的任务列表，结束后自动消失。
- 判断一段对话是不是"还没说上话的空会话"要现场问服务（`conversation.ts` 的 `isEmptyChat`），不看界面上的缓存：刚发出第一条消息时缓存里它还是空的，照缓存删会删掉正在进行的对话。
- 助手留下的确认卡片（`features/Decision.tsx`）里，`stop` 是请求停止一个批次：确认后调 `POST /api/evaluations/batches/<id>/stop`，之后的 RunLink 显示"正在停止"直到批次结束。
  卡片处理过的结果（参数提议的接受、拒绝，操作卡片的回执和它启动的批次）记在服务器上，`stores/cards.ts` 的 `markCard` 写、面板挂载和换对话时读，键是留下这张卡片的工具调用的编号。
  评测卡片的幂等号由这个编号算出（`Decision.tsx` 的 `requestID`）：换一个浏览器再点一次"确认启动"，后端按它认出已经提交过，返回原来的批次，不会再跑一批。
- 权限确认卡（`Assistant.tsx` 的 `PermissionCard`）写明操作的中文名和它涉及的对象；MCP 工具的请求只带一个 `*`，看不出要做什么，这时改用它的参数（`targetOf`）：例：`exa_web_search_exa` 显示搜索词，`exa_web_fetch_exa` 显示网址。
  逐项确认模式下会话带的规则运行时取自服务的 agent 声明（`conversation.ts` 的 `confirmRules`，只要其中 ask 和 deny 的规则），所以让一个新工具先确认只改 `.opencode/agents/studio.md`；确认卡和"操作步骤"里的中文名、图标在 `actionNames`、`toolNames`、`WEB_TOOLS` 里补一行，没列出的工具显示原名。
- "操作步骤"默认展开（`Assistant.tsx` 的 `ToolSteps`，`<details open>`），用户可以手动收起整组。
  展开后每一步一行（图标、名称、做了什么、状态），下面是一个约四行高的结果框，全文在框里滚动看，不把每一步的输出都摊开在对话里；
  标题行是按钮，点它收起或再打开这一步的结果框（`assistant.css` 的 `.step-head`），没有结果的那一步不可点。
  这一行的样子在 `StepLine` 里，后台命令结束的通知也用它：服务在后台命令结束时往对话里写一条 `<shell id=… state=… command=…>输出</shell>` 的系统说明
    （`conversation.ts` 的 `shellNote`），画成"后台命令 · 命令 · 已结束"加矮输出框（`SystemNote`），不把整条命令和全部输出摊开。
- 计划卡（`features/PlanCard.tsx`）：模型用服务的 `todowrite` 写下的计划，按时间线画出来——每一步前面标着第几步，已完成的粉色对勾、进行中的转圈、没开始的空心圈，
  进行中的一步下面挂着它之后到此刻的几次工具调用。
  界面从对话里找最近一次成功的 `todowrite`（`planOf`），之后的工具调用挂在它下面（跨轮也算）。
  未完成就钉在对话区上方（`.plan-dock`），跨轮或压缩仍然保留；完成或取消后收回写下它的那一轮，写入空清单才清除。
  压缩后模型看不到原始调用时，项目级插件从 OpenCode 的会话级计划记录补回未完成的清单。
  钉在上方时点标题整个收起，只留一行（进度条、几步、当前这一步的名字），再点展开；列表默认只列当前这一步和接下来的两步，"还有 N 步"点开看全部。
  做完了几步只写在标题的进度条和"几 / 几步"里，列表里不再加一行"已完成几步"；全部做完后卡片收回对话里，收起时只有标题这一行，点开才看每一步的对勾。
  步骤的标题由模型写，短标题的规则在 `.opencode/agents/studio.md` 的"计划"一节（动词加对象，十个字以内）。
  标题冒号后面是这一步卡在哪、怎么解决的记录（卡住时写下，解决后改成过去的记录，不删），画成浅色（`PlanCard.tsx` 的 `split`）；用户靠它回头查每一步的卡点。
  `todowrite` 自己不出现在"操作步骤"里（`conversation.ts` 的 `blocksOf` 把它滤掉）；服务侧要在 `env_studio/opencode.json` 里开 `experimental.todo`。
- 提问卡（`Assistant.tsx` 的 `QuestionCard`）：助手用服务的"提问"工具请用户拿主意。等待回答的提问读自 `GET session/<编号>/form`，事件 `form.created`、`form.replied`、`form.cancelled` 增删（`useConversation` 的 `forms`）；
  回答是 `POST session/<编号>/form/<编号>/reply`，跳过是 `DELETE …?message=…`。子代理的提问也显示在派出它的会话里；没有这张卡时助手会一直停在那个工具调用上。
- 评测通知卡（`NoticeCard`）：Studio 发来的通知消息带 `metadata.studio.notice`（后端 `assistant/watch.py`），这一轮不画用户气泡，也不给"回到这里重新开始"。
  在卡片上或评测中心里启动批次之后，前端调 `POST /api/assistant/watch` 登记监视（两个入口共用 `stores/cards.ts` 的 `submitted`），之后的已启动、已过半、已结束通知进这段对话。
  一个批次从启动到结束是一条生命周期，对话里只画一张卡（`noticeCards`）：留在它第一条通知的那一轮，内容换成最新的一条，后面几条通知的那一轮只排助手的回复。
- 评测卡片上的"检阅"把同一份配置带进评测中心（`showSetup`），只检阅不结束卡片。
  评测中心提交的 `plan_key` 与检阅来源一致时，沿用卡片幂等号，成功后把回执、批次和进度通知交给原会话。
  评测中心顶栏的助手光球（`features/AssistantOrb.tsx`）回到助手上次停着的对话：
  助手把当前对话记在工作区的 `assistantAt` 里，光球写下 `returning` 和 `openAssistant`，由那个范围的助手和 `App.tsx` 消费后清掉。
- 模型接口出错：服务自动重试期间，状态条写着"几秒后第几次重试"（`RetryWait`，事件 `session.retry.scheduled`）；
  重试无效或最终失败后，回复末尾是原因和"重试"按钮（最后一轮才有），后者把这条提问原样再发一次，不撤销这一轮里的改动。
- 输入框上方的三个浮窗（模型与思考强度、上下文用量、斜杠命令的候选列表）共用一套定位（`features/Popover.tsx` 的 `usePopoverPlace`）和外壳样式（`model-menu.css`）。
  坐标按侧栏算，不能以输入框容器 `.composer` 为定位基准：那样"模型与思考强度"的坐标会错，候选列表会被容器裁掉。
  `usePopover` 只能在浮窗挂载之后调用（放进只在打开时渲染的那个组件里）：它一上来就取浮窗的 DOM，浮窗不存在时整个页面会白屏。
- 斜杠命令（`features/SlashCommands.tsx`）：输入框开头敲 `/` 时列出服务里的命令（`GET command`）和会话操作（`/new`、`/compact`）。
  发送时开头是认得的命令名就按命令执行：服务里的命令请服务展开（`POST session/<编号>/command`），会话操作由面板执行；不认识的照普通消息发。
  命令的请求带不了题包草稿，服务里的插件沿用这个会话上一次普通消息的草稿；新对话里第一条就是命令时，助手这一轮拿不到当前环境。
- 上下文用量（`features/ContextUsage.tsx`）：输入框下方的百分比按钮，点开是占用明细和管理的浮窗，尺度和"模型与思考强度"一致。
  占用取最近一次模型调用的 tokens（输入、缓存读写、输出、推理之和）除以模型声明的窗口；进度条上的竖线是压缩阈值，按设置里的余量算出，和服务的算法一致。
  界面上让用户填的是"压缩阈值"（占到窗口的百分之几时压缩），Studio 的 `GET`、`POST /api/assistant/compaction` 和服务里的配置写的都是余量，两者相加是 100：阈值 70 存成 `"30%"`。
  没改阈值时余量原样保存，不因为换算而变。
  "上下文窗口"一行改的是当前模型的声明（`provider.<名字>.models.<模型>.limit.context`，`POST /api/assistant/context`）：保存后重读模型列表，百分比和阈值线按新窗口重算。
  两类保存都会让助手服务重启一次。
- `/connect` 是工作台之外的独立页面（`features/Connect.tsx`、`connect.css`）：给助手连接模型服务，入口是模型菜单底部的"连接新的模型服务"（在新标签页里打开，当前的工作台不受影响）。
  `main.tsx` 按地址栏里的路径决定画工作台还是画这一页，后端对 `/connect` 返回的是同一份入口页面。页面分"已连接的服务"和"添加一个服务"（登录授权、API Key、自定义接口三个标签页），
  数据都来自 `GET`、`POST /api/connect/*`：服务商和模型的名字读自后端，页面里不写任何一家。
  页面根节点带着 `.studio` 只为沿用它的调色板和字号，布局在 `connect.css` 里改回一列文档流；输入框沿用 `studio.css` 里 `form` 的样式，下拉框（`Choice`）和勾选框的位置单独排。
  API Key 只发给后端，不留在页面状态里（保存后输入框清空）。登录进行中每两秒问一次状态（`GET connect/oauth/status`）；页面刷新后接着等后端记着的那次尝试（`GET connect` 的 `pending`）。
- 浮窗里的说明文字都要能换行，不写成一整行（不给它 `white-space: nowrap`）：面板最窄 320px，按宽面板排好的一整行到了窄面板就顶出边框。
  改完浮窗在 320px 和默认宽度下各看一遍。
- 上下文的起点（`features/ContextBoundary.tsx`）：一次压缩在对话里留下一条记录（消息类型 `compaction`，带摘要和手动还是自动），记录所在的位置画一条分隔线，可以展开摘要。
  它之前的各轮标成 `data-context="out"` 变淡（还照常显示，但不再发给模型）；判断在 `conversation.ts` 的 `turns()` 里，压缩的开始、结束、失败事件都会让对话重新读一遍。
