// 章节、页内锚点、搜索与前后页共用这份目录。操作名称对齐 Studio 的连接页和 DEPLOY.md。
export type Block =
  | string
  | { code: string; label: string }
  | { image: string; caption: string }
  | { rows: string[][] }
  | { link: string; label: string }
export type Chapter = { slug: string; group: string; title: string; intro: string; parts: [string, string, ...Block[]][] }
const code = (code: string, label = '终端') => ({ code, label })
const prompt = (text: string) => code(text, '发给 AI')
const image = (image: string, caption: string) => ({ image, caption })
const table = (...rows: string[][]) => ({ rows })
const link = (label: string, link: string) => ({ label, link })
const connect = link('打开本机的模型连接页', 'http://127.0.0.1:8765/connect')
const check = '调用 adam_list_benchmarks，告诉我当前有哪些评测、各有几道本地题。只查看目录，保持文件不变。'
const deploy = `请在当前 AdamHarness 仓库根目录阅读 DEPLOY.md，按照文档在本机部署 Adam Studio。
先检查系统、工具和隐藏目录。缺少系统依赖时，列出清单等我确认。
执行 setup、doctor、start，验证首页和 /api/packages，告诉我访问地址、题目数和首题 ID。
只启动本地工作台，保持评测和公网访问关闭。密钥由我在连接页填写，请勿读取或回显本机凭据。
等我完成连接后，执行 ./studio.sh doctor --assistant，并指导我在总览中验证一次工具调用。`
const setup = code('./studio.sh setup\n./studio.sh doctor\n./studio.sh start')
export const manual: Chapter[] = [
  {
    group: '开始使用',
    slug: 'start',
    title: '快速上手',
    intro: 'Adam Studio 是 AdamHarness 的本地工作台。第一次使用，先让 AI 装好工作台，再接入模型，最后用一道小题走完评测。',
    parts: [
      [
        'deploy',
        '1 · 让 AI 安装 Studio',
        '准备好有权限访问的 AdamHarness 仓库或完整源码包。用能操作终端的编程助手打开项目根目录，确认能看到 `DEPLOY.md` 和 `studio.sh`，把下面这段话发给它。',
        prompt(deploy),
        link('查看系统要求与手动安装', 'install'),
      ],
      [
        'open',
        '2 · 打开工作台',
        '保留启动终端，在浏览器打开 AI 返回的地址。默认端口是 8765。全新安装通常能看到 50 道题，第一道是 `TAU-A01`。先打开题目、展开参数说明、点击「预览题面」，这一步只用本地题包。',
        link('打开本机 Studio', 'http://127.0.0.1:8765'),
        image('workspace.jpg', '左侧选题，中间编辑条件，右侧向 Adam 提问。图中为另行接入的 TodoList 示例。'),
      ],
      [
        'models',
        '3 · 配置两类模型',
        table(
          ['你要做什么', '配置位置', '何时生效'],
          ['让 Adam 对话、查题库、调工具', '添加一个服务', '新对话'],
          ['让模型做题、模拟用户或评分', '评测用的模型 → 通道与角色', '下一次评测'],
        ),
        connect,
        link('配置 Adam 助手模型', 'assistant'),
        link('配置评测模型与角色', 'models'),
      ],
      [
        'verify',
        '4 · 验证助手',
        '在「总览」新建对话，发送下面的指令。展开操作记录，检查工具名称和各题库的数量。这次对话会使用你选择的模型。',
        prompt(check),
      ],
      [
        'first',
        '5 · 跑通第一题',
        '下载 Inbox 示例题包，让 Adam 接入并准备单题评测。确认模型、任务量和预算后运行，在成绩卡中核对模型答案。',
        link('跟做 Inbox 图文教程', 'inbox'),
      ],
    ],
  },
  {
    group: '开始使用',
    slug: 'install',
    title: '安装与启动',
    intro: '以下命令在 AdamHarness 源码根目录以普通用户执行。也可以把快速上手中的部署指令交给 AI。',
    parts: [
      [
        'source',
        '准备源码',
        '从项目维护者取得完整源码包，或使用已授权的仓库克隆地址。完整解压，保留隐藏的 `.opencode/`。检查根目录中的 `DEPLOY.md`、`studio.sh`、`env_studio/` 和 `benchmarks/`。',
        link('复制 AI 部署指令', 'start#deploy'),
      ],
      [
        'requirements',
        '环境要求',
        '首版目标环境是支持 AVX2 的 Linux x86-64。准备 Bash、Git、uv、Node.js 22.12 及以上、npm 和 ripgrep。首次安装需访问 PyPI 和 npm，uv 会查找或下载 Python 3.12。',
        code(`uname -sm
grep -qw avx2 /proc/cpuinfo && printf 'AVX2 OK\\n'
git --version && uv --version
node --version && npm --version && rg --version
test -f .opencode/plugins/studio.ts && test -f env_studio/opencode.example.json && echo '源码完整'`),
      ],
      [
        'commands',
        '安装、自检、启动',
        setup,
        table(
          ['命令', '完成后应看到'],
          ['setup', '工作台虚拟环境、前端、OpenCode 和本地配置已准备好'],
          ['doctor', '前端、默认题面、评测选项检查结果；缺少的配置会单列'],
          ['start', '本地访问地址。保持此终端运行'],
        ),
        '首次只浏览题库时，可先跳过模型和评测运行环境配置。',
      ],
      [
        'verify',
        '验证工作台',
        '另开一个终端，在仓库根目录发出请求。使用自定义端口时，下面两个地址一起修改。',
        code(`curl --noproxy '*' -fsS http://127.0.0.1:8765/ >/dev/null && echo 'Studio OK'
curl --noproxy '*' -fsS http://127.0.0.1:8765/api/packages | env_studio/.venv/bin/python -c 'import json,sys; rows=json.load(sys.stdin); print(len(rows),rows[0]["task_id"])'`),
        '初装预期输出 `50 TAU-A01`。已有题包会影响数量和顺序。',
      ],
      [
        'restart',
        '换端口与再次启动',
        '端口占用时，另选端口，例如 8876。按 `Ctrl+C` 停止服务。下次直接运行 `./studio.sh start`。工作台能执行本地命令，请保持仅本机访问。',
        code('STUDIO_PORT=8876 ./studio.sh start'),
      ],
    ],
  },
  {
    group: '配置',
    slug: 'assistant',
    title: '连接 Adam 助手',
    intro: '在对话输入框下方打开模型菜单，选择「连接新的模型服务」。连接页上半部分管理 Adam 的对话和工具调用。',
    parts: [
      [
        'choose',
        '选择连接方式',
        connect,
        table(
          ['手头有什么', '选择', '怎么操作'],
          ['可登录的账号', '登录授权', '选择服务，开始登录，授权后按提示返回'],
          ['服务商密钥', 'API Key', '查找服务，填写密钥和要求的账号信息，点「连接」'],
          ['自建或兼容接口', '自定义接口', '填写根地址、协议、模型 ID，保存'],
        ),
      ],
      [
        'custom',
        '自定义接口',
        '示例用 `lab` 表示本地服务名称，`glm-5.3-flash` 表示本例使用的模型 ID。请用你自己的服务地址与模型名替换。',
        image('assistant.png', '添加一个服务 → 自定义接口。示例仅展示字段，密钥在本机填写。'),
        table(
          ['字段', '填写方法'],
          ['名字 / 显示名', '名字用于识别服务，显示名可省略'],
          ['Base URL', '服务根地址，如 https://api.example.com/v1；保留服务商要求的版本路径'],
          ['接口协议', '按服务选择 Chat Completions 或 Responses API'],
          ['API Key', '在连接页输入；免密接口留空'],
          ['模型名', '点击「拉取模型」后选择，或填写接口接受的精确 ID'],
          ['上下文 / 最大输出', '按模型限制填写，单位为 tokens'],
        ),
        '确认接口支持流式输出与工具调用。勾选「保存后让 Adam 用这个模型」，点击「保存」。',
      ],
      [
        'switch',
        '切换模型与推理强度',
        '在「已连接的服务」切换默认模型，也可以在输入框下方打开模型菜单，切换当前对话使用的模型与服务提供的思考档位。页面保存后新建对话验证。',
      ],
      [
        'test',
        '检查配置与工具调用',
        code(`./studio.sh doctor --assistant
curl --noproxy '*' -fsS http://127.0.0.1:8765/opencode/api/agent/studio >/dev/null && echo 'Agent OK'`),
        '自检通过后，在「总览」新建对话并发送：',
        prompt(check),
        '展开操作卡，检查 `adam_list_benchmarks` 是否返回本地题库。若只回复文字，核对模型的工具调用能力和接口协议。',
      ],
      [
        'keys',
        '密钥保存位置',
        'Studio 将密钥保存在根目录 `.env`，`env_studio/opencode.json` 只存变量引用。手动编辑过配置后，在更新中心重启 Studio。',
        link('连接失败或 401 的处理方法', 'faq#auth'),
      ],
    ],
  },
  {
    group: '配置',
    slug: 'models',
    title: '评测模型与角色',
    intro: '评测按角色选择模型。例如 τ² 的客服 Agent 和模拟用户可以分别使用不同模型。先建通道，再把通道分配给角色。',
    parts: [
      [
        'channel',
        '添加或修改通道',
        connect,
        '向下找到「评测用的模型」，展开「添加或修改通道」。为这条通道取一个可识别的名字，填写兼容接口的 Base URL 和密钥，拉取或手动输入模型名。',
        image('channel.png', '通道表单。可指定推理强度、最大输出和上下文窗口。'),
        '服务需要代理时，在本机填写代理地址。保存后确认通道出现在列表中，检查模型名和密钥状态。',
      ],
      [
        'role',
        '绑定默认角色',
        image('models.png', '示例把被测模型和用户模拟器都指向 lab。实际使用时可以分开指定。'),
        table(
          ['角色', '用途'],
          ['solver', '执行题目，生成回答或工具调用'],
          ['user_simulator', '模拟对话中的用户，例如 τ² 的客户'],
          ['其他角色', '按照评测声明选择需要的裁判、辅助模型等'],
        ),
        '在角色所在行的下拉菜单中选择通道。未带评测名的角色是默认值，下一次启动评测生效。',
      ],
      [
        'scope',
        '只为一个评测换模型',
        '在「给某个评测单独指定」选择 `tau2bench`、用途 `solver` 和目标通道，点「指定」。再按需要配置 `user_simulator`。要撤销覆盖，点击该行「回到缺省」。',
      ],
      [
        'verify',
        '运行前核对',
        '在评测中心选择该题集，查看实际生效的模型。若页面标有临时覆盖，先核对运行时环境变量。删除通道前，把仍在使用它的角色切换到其他通道。',
        '角色与通道映射保存在 `envscaler/shared/llm.yaml`，密钥由连接页写入 `.env`。出现旧版配置提示时可点「整理成新写法」。',
      ],
    ],
  },
  {
    group: '配置',
    slug: 'features',
    title: '功能配置与权限',
    intro: '根据任务开启联网、选择助手范围，再决定哪些操作需要确认。第一次接入外部题库，建议保留逐项确认。',
    parts: [
      [
        'web',
        '开启联网检索',
        connect,
        '在「联网检索（可选）」中填入 Exa API Key，点击「开启」。Studio 会先发送一次搜索验证，成功后保存配置。',
        image('search.png', '已连接模型后，可在同一页面单独开启 Exa。'),
        '新建对话，尝试下面的请求。逐项确认模式会在搜索和读取网页前请求授权。随时可在连接页关闭检索，密钥仍保留在本机。',
        prompt('搜索 τ²-Bench 的官方仓库，读取 README，列出依赖、数据和评分器。先给我接入方案，等我确认后再安装。'),
      ],
      [
        'scope',
        '本题与总览',
        table(
          ['模式', '适合的操作'],
          ['本题', '解释当前任务、提出参数修改、选择轨迹摘要'],
          ['总览', '跨题库搜索、准备评测、接入新的 Benchmark'],
        ),
        '点击进入沉浸模式可并排看对话和工具卡，按 Esc 返回。通过「新对话」清空当前上下文。',
      ],
      [
        'permissions',
        '操作授权与 AskUser',
        '输入框旁的盾牌用于切换权限模式。「逐项确认」让你审阅联网、文件改动与本机命令。点击「允许一次」只授权当前请求；「总是允许」会记住对应规则。',
        '「完全访问」会自动放行多数操作，仅在信任项目和执行环境时使用。本题与总览分别记住权限设置。AskUser 问题卡用来确定版本、题量或模型范围，选择选项后点「回答」。',
      ],
      [
        'context',
        '附件与执行中引导',
        '点击回形针添加图片、PDF 或文本。发送前检查题面和附件能否交给当前模型服务。运行中输入新要求并点「引导」，Adam 会在下一步优先处理。用停止按钮中断当前回复。',
      ],
      [
        'machine',
        '机器、代理与容器网络',
        '仅看题和对话可沿用本地默认设置。接入有容器或代理需求的评测时，对照 `configs/machine.example.toml` 在 `configs/machine.toml` 设置网关、中继端口、Docker 网桥与地址池。',
        code('python3 tools/machine_config.py check'),
        '检查列出的缺项与影响，按本次评测的需求补齐。',
      ],
    ],
  },
  {
    group: '工作台',
    slug: 'editor',
    title: '编辑环境与创建分支',
    intro: '从原题复制一组可追溯的实验条件，保留原始对照。先在一题上只改一个维度，确认题面差异后再扩展到一组题。',
    parts: [
      [
        'choose',
        '选择原题',
        '在环境包目录搜索 `TAU-A01`，展开任务说明和「初始状态」。点击参数旁的问号，查看可选值、当前配置和影响。',
        image('workspace.jpg', '环境编辑器：从目录选题，按参数分组检查草稿。'),
      ],
      [
        'modify',
        '手动调整或让 Adam 提议',
        '锁定需要保持一致的参数，例如随机种子。切到「本题」，描述要改变的条件，核对建议卡的前后值和评分口径，点击「应用到草稿」。',
        prompt('保留原来的随机种子，只修改初始手机状态。请列出修改前后的差异，等我确认。'),
        image('patch.jpg', 'TodoList 示例：两项改动在同一张卡片中逐项确认。'),
      ],
      [
        'branch',
        '保存分支',
        '点击「预览题面」，核对用户目标和成功标准，再点「创建分支」。用可读的名称记录唯一改动，例如 `mobile-state-01`。需要回到默认值时，使用「载入配置」。',
        '生成分支后，在评测中心检查验收状态。τ² 的离线验收还需要对应上游代码、数据和专用运行环境。',
        link('进入首页环境编辑器', '/#editor'),
      ],
    ],
  },
  {
    group: '工作台',
    slug: 'inbox',
    title: '跟做：接入 Inbox',
    intro: '用一个标准文本题走通首次接入。下载包中有一道题、一个可调时间参数和一份独立答案。下方可直接展开文件和操作卡。',
    parts: [
      [
        'example',
        '预览题包与接入卡',
        '在本机完成部署并选好助手和评测模型后，按图操作。网页中的卡片使用示例记录；正式提交请回到本机 Studio。',
      ],
      [
        'check',
        '核对结果',
        '在评测中心打开刚才的批次，核对 `INBOX-01`、默认截止时间 16:00、重复 1 次。标准答案是「回复邮件」，评分器按完整文本进行匹配。若模型额外解释原因，检查题面中对输出格式的要求。',
      ],
    ],
  },
  {
    group: '工作台',
    slug: 'benchmark',
    title: '接入外部 Benchmark',
    intro: '将上游地址和想验证的范围交给 Adam。connect-benchmark 技能会把题库、独立运行时和适配器接入同一个工作台。',
    parts: [
      [
        'source',
        '交代来源和边界',
        '在总览发出请求。联网开启后，Adam 可以查阅仓库、论文和安装说明。先核对版本与数据许可，再通过问题卡确定子集、角色和预算。',
        prompt(
          '用 connect-benchmark 检查 sierra-research/tau2-bench。先查官方文档和本项目已有适配器，固定项目要求的版本。先验收 TAU-A01；安装前列出命令、依赖和磁盘需求，等我确认。正式评测单独确认。',
        ),
      ],
      [
        'runtime',
        '安装专用运行环境',
        'τ² 的示例题库已随项目提供。实际运行时还要准备对应版本的上游源码、模拟器说明和领域数据。Adam 在评测自己的虚拟环境或容器中安装依赖。',
        table(
          ['位置', '应包含'],
          ['benchmarks/<名称>/', '题包、版本信息、上游数据和独立运行环境'],
          ['env_interface/adapters/<名称>/', '列题、配置、执行、原生评分和轨迹接口'],
          ['tools/collectors/', '按需提供用量与效率采集器'],
        ),
        '在授权卡核对操作目标，选择「允许一次」。有现成适配器时先检查兼容性和缺失文件。',
      ],
      [
        'accept',
        '从离线验收到正式批次',
        '先创建对照分支并离线验收。以 `TAU-A01-base` 为例，验收会检查任务、轨迹初始化、评分条件和预算。若缺失 `simulation_guidelines_tools.md`，按固定版本补齐用户模拟器资料后重试。',
        code(
          'env_studio/.venv/bin/python -B -m env_interface list --benchmark tau2bench\nenv_studio/.venv/bin/python -B -m env_interface acceptance tau2bench TAU-A01-base',
        ),
        '验收通过后，从评测中心提交单题批次，核对模型、执行框架、费用和时限。批次完成后检查原生评分、轨迹和用量，再扩展题集。',
        link('查看分步接入演示', '/#benchmarks'),
      ],
    ],
  },
  {
    group: '工作台',
    slug: 'evaluation',
    title: '运行评测',
    intro: '先检查题库自己的运行环境和模型角色，再按题集、范围和重复次数计算实际任务量。',
    parts: [
      [
        'select',
        '选题集和执行框架',
        '进入评测中心，选择评测、执行框架、模型和题集。第一次接入优先使用原生执行框架。需要小范围试跑时，调整题集并选「只用于本批」。',
        image('evaluation.jpg', '对照示例：原题与精简分支各运行一次。'),
      ],
      [
        'plan',
        '确认工作量',
        '选择仅原题、仅分支或原题与分支，以该评测支持的范围为准。两道任务各重复三次，共六次试验；并发数决定同一时间运行多少次。',
        '点击「检查并启动」，核对最终题单、模型、并发、时限与预算。点击「启动评测」后才会向所选模型发出任务请求。',
      ],
      [
        'batch',
        '一次安排多套评测',
        '在首页交互示例里，勾选 TodoList 和 Inbox，或点「全选」一次选中十套。可以点「一键启动」，也可以把题库与时间告诉 Adam。核对勾选范围和触发时间后，预演批次，再点某一行查看轨迹。',
        prompt('每天 09:00 跑 TodoList 和 Inbox'),
        link('试试批量评测', '/#evaluations'),
      ],
      [
        'review',
        '查看成绩与用量',
        '在运行记录打开批次。先核对完成、失败和超时数量，再看各试次的原生评分、耗时、工具调用及 token。遇到失败，先辨别是运行时错误还是评分未通过。',
        link('查看轨迹分析', 'trace'),
      ],
    ],
  },
  {
    group: '工作台',
    slug: 'trace',
    title: '查阅与分析 Trace',
    intro: '把得分对应到模型的每一步操作。结合题面、调用参数、返回值与原生检查，确定是哪一步改变了结果。',
    parts: [
      [
        'find',
        '找到试次',
        '从评测中心进入「运行记录」，打开目标批次的任务详情，按分支和试次 ID 找到「日志与轨迹」。先记录模型名与试次 ID，避免混淆重复运行。',
        image('trace.jpg', '复盘示例：左侧核对模型回复和环境返回，右侧查看 Adam 读取的记录与定位依据。'),
      ],
      [
        'replay',
        '核对调用链',
        '以 TodoList 为例，依次看 `complete`、`add`、`remove` 和 `pending_first`。删除是否命中「同步进度」？排序后「测试登录」是否移到了末尾？逐项对照原生检查。',
      ],
      [
        'read',
        '让 Adam 按批次读全轨',
        '在总览中给出批次编号。Adam 先用 `adam_get_results` 找到题目和试次下标，再用 `adam_get_trajectory` 读取题面、回复、工具参数和返回。长轨迹可按 `from` 和 `count` 翻页，增大 `clip` 可读到被截断的长输出。',
        prompt(
          '复盘批次 <批次编号>。先列出未通过、超时和运行错误的试次。选第一条未通过的记录，读完整轨迹和可用的原生用量，引用第一处异常的原文，给出最小复测方案。',
        ),
        table(
          ['读到的指标', '怎么核对'],
          ['reward、passed', '核对原生评分条件和失败项'],
          ['steps、tool_calls', '轨迹包含题面与回复，步数和工具调用数分开看'],
          ['total_tokens、output_tokens', '对照每次试验的用量文件，结合原始回复查看输出'],
          ['cost_usd', '按已匹配的价格查看费用，空值表示未计价'],
        ),
        '示例中，glm-5.3-flash 一次给出了 4 个操作。将同一份回答交给执行器，在 3 次和 4 次调用预算下分别运行。前者停在 remove，顺序检查失败；后者执行 pending_first，三项全部通过。两次回放共用一次生成的 333 tokens。',
      ],
      [
        'attach',
        '附加单条轨迹摘要',
        '在本题模式点「选择轨迹摘要」，选择目标试次并点「附加到对话」。核对输入框上方的试次 ID，再发送问题。',
        prompt('按原生评分条件逐项核对这条轨迹，引用对应的工具调用和返回值。指出第一处偏差，并给一个只改一项环境参数的复现实验。'),
        link('打开 Trace 交互示例', '/#traces'),
      ],
    ],
  },
  {
    group: '维护',
    slug: 'updates',
    title: '更新、备份与迁移',
    intro: '更新前保存本地配置和实验记录，等正在执行的评测、对话与后台任务结束。',
    parts: [
      [
        'backup',
        '备份工作区',
        '把下列资料备份到受保护的本机目录。配置、对话和运行记录可能含敏感数据。',
        table(
          ['类别', '内容'],
          ['配置', '.env、env_studio/opencode.json、envscaler/shared/llm.yaml、configs/machine.toml'],
          ['可选配置', 'configs/pricing.local.yaml、env_studio/.access.env、site.local.json'],
          ['会话与登记', 'cache/env-studio/、benchmarks/.studio-registered/'],
          ['题包与产物', '各评测的 output/、task-packages/branches/、自定义题包与代码'],
        ),
      ],
      [
        'update',
        '更新中心',
        '打开「更新中心」，检查正式版、阅读变更后安装。点击「重新构建并重启」，服务沿用当前端口和终端。若出现同一文件冲突，先对照清单处理本地修改。',
      ],
      [
        'migrate',
        '迁移到新目录',
        '在新目录解压源码并执行 setup。对照新模板迁移本地配置，用备用端口检查助手、首题与历史记录。两套 Studio 分别使用独立状态目录。需要回退时，先停止新版，再用旧目录与备份启动。',
      ],
    ],
  },
  {
    group: '维护',
    slug: 'faq',
    title: '常见问题',
    intro: '按出现问题的位置逐段检查。先验证本机服务，再查助手通道，最后查具体评测的运行条件。',
    parts: [
      [
        'setup',
        '安装中断或端口冲突',
        '确认磁盘空间和软件源连通性，执行 `uv python find 3.12`。补齐工具后重新运行 `./studio.sh setup`。端口冲突用 `STUDIO_PORT=8876 ./studio.sh start`。',
        setup,
      ],
      [
        'auth',
        '对话报 401、找不到模型或工具未调用',
        '在连接页核对服务、协议和准确的模型 ID。Base URL 通常以 `/v1` 结尾，具体请求路径由客户端追加。检查模型是否支持流式输出与工具调用。重新选定服务后新建对话。',
        link('分步验证助手', 'assistant#test'),
      ],
      [
        'web',
        '没有联网工具或搜索报错',
        '检查「联网检索（可选）」的开启状态和 Exa 密钥。确认本机可以访问 `mcp.exa.ai`，重新保存后在新对话中测试。',
      ],
      [
        'run',
        '可以看题，评测却无法启动',
        '先看缺失的是角色、通道、密钥还是上游环境。为缺少的角色选择通道；若通道缺密钥，在「添加或修改通道」补齐。再核对上游数据、容器网络和分支验收结果。',
        link('检查评测通道', 'models#role'),
      ],
      [
        'updates',
        '更新中心无法读取 Release',
        '先确认当前账号有仓库访问权限。使用 GitHub CLI 时执行 `gh auth login`；使用 Git 凭据时，在项目目录检查能否读取远端版本信息。',
      ],
    ],
  },
]
