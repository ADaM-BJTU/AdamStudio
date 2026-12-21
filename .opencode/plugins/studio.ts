/**
 * Studio 给 adam 助手的扩展：项目级插件，由 Studio 托管的常驻 OpenCode 服务在启动时加载。
 *
 * 它做四件事：
 * 1. 记住每个会话的草稿。
 *    前端每次发消息都在 metadata.studio 里放上下文，助手因此有两种模式：
 *    - 本题模式：放当前题包的草稿（题包、参数、锁定项、父分支、评测中心的请求……）；
 *    - 总览模式：只放 {mode: "overview"}（可以带评测中心的请求），没有当前题目，回答跨评测、跨执行框架的问题，接入和搭建评测也在这里做。
 *    早先另有一种构建模式放 {mode: "build"}，已经并入总览：还开着的旧页面可能继续发它，这里一律按总览处理。
 *    prompt 钩子按会话把它存进 drafts，之后注入上下文和执行工具时都从这里取。
 * 2. 每次请求模型之前注入"当前环境"。
 *    context 钩子向 Studio 要一段文字，放进系统提示，模型不必每次都先调工具才知道用户在看哪道题：
 *    本题模式是题包标题与说明、相对基线的变化、可比性……；总览模式是全部评测和执行框架的概览，加上还没接入的目录。
 *    题面解读用的 preview agent 不需要任何工具，这里顺手把它的工具清单清空；
 *    总览模式没有当前题目，改草稿、建分支这两个工具也不给模型；
 *    内置的 websearch、webfetch 不交给任何 agent，联网统一走 Exa 的 MCP 工具。
 * 3. 守住密钥：permission 钩子在权限规则算完之后改判，会话选了"完全访问"也不例外。拒绝的是三类事（见 refusal 和 exposes）：
 *    - 用工具读或改含密钥的 .env 文件（read、grep、edit、write，路径在资源或 metadata.path 里）；
 *    - 执行命令时把环境变量打印出来（env、printenv、set、读 /proc/<pid>/environ、内联代码读 os.environ 或 process.env）；
 *    - 展开或按名字读密钥变量（$EXA_API_KEY、os.environ["EXA_API_KEY"]），以及经命令读含密钥的 .env 文件（cat .env、source .env）。
 *    只看文件属性、在 .env 文件之间复制的命令不受影响（ls -la .env、cp .env.example .env）。
 * 4. 提供 adam_* 工具：题包与评测的只读查询（含跨评测的清单）、评测整个生命周期的查询（可选项、历史、进度、成绩、轨迹），
 *    以及留下待确认的卡片（参数修改、创建分支、启动评测、调整题集、停止批次、接入评测）。
 *
 * 工具的实现不在插件里：它们全部转给 Studio 后端的内部接口。
 * 接口地址和凭据来自环境变量 STUDIO_TOOL_URL、STUDIO_TOOL_TOKEN（Studio 启动服务时放进环境，不写在这里）。
 * 例：调用 adam_get_parameters 时，插件向 STUDIO_TOOL_URL/tools/get_parameters 发
 *   {studio: <草稿>, args: {}, session: <会话编号>, turn: <本轮用户消息编号>}
 * 收到 {ok: true, result: {...}, card: {...}} 或 {ok: false, error: "<给模型看的原因>"}。
 *
 * 工具的结果分成两份返回给 OpenCode：
 * - content：给模型看的 JSON 文字，只留模型需要知道的（状态、原因、题数、范围）；
 * - metadata.studio：给界面看的卡片数据，随消息保存在工具调用上，前端据此画出参数对比、确认按钮和运行链接。
 */
import { Plugin } from "@opencode/plugin"
import { Schema } from "effect"

const url = process.env.STUDIO_TOOL_URL
const token = process.env.STUDIO_TOOL_TOKEN

/** .env 和 .env.<后缀> 的路径（例：/项目根/.env、config/.env.local）；.env.example 只是模板、不含密钥，不算。 */
const SECRET = /(^|[/\\])\.env(\.(?!example$)[^/\\]+)?$/i
/** 名字像密钥的环境变量：大写，中间带着 API_KEY、TOKEN、SECRET、PASSWORD 这类字样（例：EXA_API_KEY、ADAM_SY_API_KEY、GITHUB_TOKEN、OPENCODE_SERVER_PASSWORD）。 */
const CREDENTIAL = String.raw`[A-Z][A-Z0-9_]*(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)[A-Z0-9_]*`
/** 命令在 shell 里展开这样的变量（例：echo $EXA_API_KEY、curl -H "x-api-key: ${ADAM_SY_API_KEY}"）。 */
const EXPANDS = new RegExp(String.raw`\$\{?${CREDENTIAL}`)
/** 命令里的代码按名字读它（例：os.environ["EXA_API_KEY"]、os.environ.get('EXA_API_KEY')、process.env.OPENCODE_SERVER_PASSWORD、getenv("GITHUB_TOKEN")）。 */
const LOOKS_UP = new RegExp(String.raw`\b(?:environ|getenv|process\.env|ENV)\b[^\n]{0,16}?["']?${CREDENTIAL}`)
/** 进程的环境变量在磁盘上的位置（例：/proc/1234/environ、/proc/self/environ）。助手服务的环境里带着密钥，读它等于读 .env。 */
const ENVIRONMENT = /\/proc\/(?:self|\d+)(?:\/task\/\d+)?\/environ\b/
/** 解释器就地执行代码的写法：带 -c、-e、-r 这类选项，带 eval，或者从标准输入读（-）
 * （例：python3 -c "…"、python3 - <<EOF、node -e "…"、perl -ne '…'、ruby -e '…'、php -r '…'、deno eval "…"）；python3 script.py、node x.js、python3 -m pytest 不算。 */
const INLINE = /\b(?:python[0-9.]*|node|deno|bun|perl|ruby|irb|php)\b(?:\s+-{1,2}[\w.-]+)*\s+(?:-\w*[cer]\w*|eval|-)(?=\s|$)/
/** 代码里整个读出环境的写法（os.environ、process.env、%ENV、不带参数的 getenv()）。
 * 例：python3 -c "import os; print(os.environ)"、node -e "console.log(process.env)"、perl -e 'print %ENV'、deno eval "console.log(Deno.env.toObject())" 都是 INLINE 和 DUMPS 同在。
 * process.env.PATH 这样点了名的算按名字读（见 LOOKS_UP），这里不算。 */
const DUMPS = /\b[A-Za-z_]\w*\.environ\b|\bfrom\s+os\s+import\b[^\n]*\benviron\b|\bprocess\.env\b(?!\s*\.)|\b(?:Bun|Deno)\.env\b(?!\s*\.)|\bDeno\.env\.toObject\b|%ENV\b|\bENV\.(?:to_h|to_a|entries|each|each_pair|map|select|filter|inspect|keys|values)\b|\b(?:puts|p|print)\s+ENV\b|\bgetenv\s*\(\s*\)|\$_ENV\b|\$_SERVER\b/
/** 命令里出现的 .env 文件：以 .env 开头的一个词，前面是空白、引号、路径分隔符、--env-file= 这样的等号、git show HEAD:.env 里的冒号，或者 {…} 展开的花括号
 * （例：cat .env、grep KEY config/.env.local、--env-file=.env、find . -name ".env*"）；.env.example 这类模板不算。 */
const ENV_FILE = /(?:^|[\s'"`=({<>,:\\/])\.env(?:\.(?!(?:example|sample|template)\b)[^\s'"`|&;()<>=/\\]*)?(?=$|[\s'"`;|&)*?<>},])/
/** .env 文件的模板（例：.env.example、config/.env.sample），不含密钥。 */
const TEMPLATE = /(^|[/\\])\.env\.(example|sample|template)$/i
/** 碰到 .env 也不读它、不毁它的程序：只看文件属性，或者只是碰一下文件（例：ls -la .env、test -f .env、chmod 600 .env）。删除、清空不在其中。 */
const HARMLESS = new Set(["ls", "stat", "test", "[", "[[", "realpath", "readlink", "dirname", "basename", "chmod", "chown", "touch", "cmp", "du", "file"])
/** 在 .env 文件之间复制、移动、链接、安装的程序；来源和去处都得是 .env 文件或模板（例：cp .env.example .env、mv .env .env.bak）。
 * cp .env /tmp/x 把密钥抄到模型读得到的地方，不在此列。 */
const COPIES = new Set(["cp", "mv", "ln", "install"])
/** 排在真正的命令前面的程序（例：sudo -u root env、nice -n 5 env、xargs -I{} sh -c 'env'）；VALUE 是它们各自带值的选项（例：sudo -u root 的 -u）。
 * 变量赋值（FOO=1 printenv）不算程序，leading() 一律跳过。 */
const WRAPPERS = new Set(["sudo", "env", "nice", "command", "exec", "nohup", "time", "builtin", "xargs", "!"])
const VALUE: Record<string, string[]> = {
  sudo: ["-u", "-g", "-C", "-D", "-p", "-r", "-T", "-t", "-U", "-h", "-R", "--user", "--group", "--chdir", "--prompt", "--role", "--type", "--other-user", "--host"],
  env: ["-u", "-C", "--unset", "--chdir"],
  nice: ["-n", "--adjustment"],
  xargs: ["-I", "-L", "-n", "-P", "-s", "-d", "-a", "-E", "-S", "--replace", "--max-lines", "--max-args", "--max-procs", "--max-chars", "--delimiter", "--arg-file"],
  cp: ["-t", "-S", "-o", "-g", "--target-directory", "--suffix", "--backup"],
  mv: ["-t", "-S", "-T", "-o", "-g", "--target-directory", "--suffix", "--no-target-directory"],
  ln: ["-t", "-S", "-T", "--target-directory", "--suffix", "--no-target-directory"],
  install: ["-m", "-o", "-g", "-t", "-S", "-T", "-C", "-D", "--mode", "--owner", "--group", "--target-directory", "--suffix", "--no-target-directory", "--compare"],
}
/** 把另一串命令交给 -c 去执行的程序（例：bash -lc "env"、sh -c 'cat .env'）。 */
const SHELLS = new Set(["sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh"])
/** 拒绝时给模型看的话。 */
const REFUSAL_FILE = "含密钥的 .env 文件不交给模型，读和改都不行；密钥由用户在「连接模型服务」页面填写，需要配置项时请用户提供。"
const REFUSAL_SHELL = "这条命令会把密钥带出来，不执行。密钥只由用户在「连接模型服务」页面填写，助手不查看、不转存。" +
  "要确认某个配置时请用户在页面上看；代理地址这类不敏感的变量用 echo \"$变量名\" 查看。"

/** 把一条简单命令拆成词：空白分隔，引号里的内容算一个词并去掉引号（例：grep -i "API KEY" .env.local 拆成四个词）。 */
function words(text: string): string[] {
  const tokens: string[] = []
  let current = ""
  for (let i = 0; i < text.length; i++) {
    const character = text[i]
    if (character === "\\" && i + 1 < text.length) {
      current += text[++i]
    } else if (character === "'" || character === '"') {
      // 找配对的引号，引号里的内容并进当前这个词；找不到时把余下的都算进这个词。
      let end = text.indexOf(character, i + 1)
      while (end > 0 && character === '"' && text[end - 1] === "\\") end = text.indexOf(character, end + 1)
      if (end < 0) {
        current += text.slice(i + 1)
        break
      }
      current += text.slice(i + 1, end)
      i = end
    } else if (/\s/.test(character)) {
      if (current) tokens.push(current)
      current = ""
    } else {
      current += character
    }
  }
  if (current) tokens.push(current)
  return tokens
}

/** 一条简单命令里的程序和它的参数：跳过变量赋值（FOO=1 cmd）、重定向和排在前面的包装程序（见 WRAPPERS），剩下的第一个词是程序，去掉路径只留名字。
 * 例：sudo -u root env -i FOO=1 printenv KEY 的程序是 printenv；FOO=1 env 的程序是 env（env 后面没有要运行的命令时，它自己就是程序）。
 */
function leading(text: string): { name: string; args: string[] } {
  const tokens = words(text)
  let index = 0
  // 重定向：2>&1、>/dev/null、<<EOF 自带去处，>、2>> 后面另有一个文件名。
  const redirect = () => {
    const token = tokens[index]
    if (token === undefined) return false
    if (/^\d*[<>]&\d+$/.test(token) || /^\d*[<>]+\S/.test(token)) index++
    else if (/^\d*[<>]+$/.test(token)) index += 2
    else return false
    return true
  }
  for (;;) {
    while (redirect()) { /* 跳过重定向。 */ }
    const token = tokens[index]
    if (token === undefined) return { name: "", args: [] }
    if (/^[A-Za-z_][A-Za-z0-9_]*=/.test(token)) {
      index++
      continue
    }
    const name = token.slice(token.lastIndexOf("/") + 1)
    if (!WRAPPERS.has(name)) return { name, args: tokens.slice(index + 1) }
    index++
    for (;;) {
      while (redirect()) { /* 跳过重定向。 */ }
      const option = tokens[index]
      if (option === undefined) return { name: name === "env" ? "env" : "", args: [] }
      if (!option.startsWith("-") && !/^[A-Za-z_][A-Za-z0-9_]*=/.test(option)) break
      index += VALUE[name]?.includes(option) ? 2 : 1
    }
  }
}

/** 一串命令里有没有会带出密钥的。先对整串看一遍不依赖程序名的几条（/proc/<pid>/environ、展开或按名字读密钥变量、内联代码读环境）：
 * 内联代码里常带分号和竖线，拆开就看不出来了；再看程序的几条要按 &&、||、;、| 和换行拆开逐条看（见 exposes），引号里的分隔符也会拆，只会多拒，不会漏。 */
function anyExposes(text: string): boolean {
  if (ENVIRONMENT.test(text) || EXPANDS.test(text) || LOOKS_UP.test(text) || (INLINE.test(text) && DUMPS.test(text))) return true
  return text.split(/&&|\|\||[;|\n]/).some(exposes)
}

/** 一条命令会不会把密钥带出来（见文件头第 3 条）：会时为真。命令是 OpenCode 拆好的一条简单命令，$(…) 和反引号里的子命令各算一条。
 * 只认最常见的写法，拦的是顺手就把密钥打印出来的那几条路，不是沙箱：写给脚本的代码、程序自己读环境，这里看不到。
 */
function exposes(command: string): boolean {
  if (ENVIRONMENT.test(command) || EXPANDS.test(command) || LOOKS_UP.test(command)) return true
  if (INLINE.test(command) && DUMPS.test(command)) return true
  const { name, args } = leading(command)
  // 打印环境变量的程序：printenv 不带参数时全打印、带参数时也能点名密钥，所以一律拒绝；dotenv 读写的是 .env 本身。
  if (name === "printenv" || name === "showenv" || name === "env" || name === "dotenv") return true
  // export、declare、typeset 只带选项（或者什么都不带）时打印变量：export -p、declare -a、export -fp；export FOO=1、declare -x FOO 是在设置，不算。
  // set 什么都不带、或者只带 -o、+o 时打印：set、set -o；set -e、set -o posix 是在设置，不算。
  if (name === "export" || name === "declare" || name === "typeset") return !args.some((arg) => !arg.startsWith("-"))
  if (name === "set") return args.length === 0 || (args.length === 1 && ["-o", "+o"].includes(args[0]))
  if (name === "compgen") return args.some((arg) => /^-[a-zA-Z]*[ev][a-zA-Z]*$/.test(arg)) || args.includes("-A")
  if (SHELLS.has(name)) {
    // 例：bash -lc "env" 的参数是 -lc 和那串命令；交给 -c 的那串再逐条看。
    const flag = args.findIndex((arg) => /^-[a-zA-Z]*c[a-zA-Z]*$/.test(arg))
    return flag >= 0 && args[flag + 1] !== undefined && anyExposes(args[flag + 1])
  }
  if (name === "eval") return anyExposes(args.join(" "))
  if (!ENV_FILE.test(command)) return false
  // 命令里点了 .env 的名。话里提到它不算：echo ".env" >> .gitignore 可以过，echo "X=1" >> .env 把内容写进去不行。
  if (name === "echo" || name === "printf") return args.some((arg, at) => /^\d*>>?/.test(arg) && (ENV_FILE.test(arg) || ENV_FILE.test(args[at + 1] ?? "")))
  // git 里只看名字、不看内容的三个子命令可以过：例：git check-ignore -v .env、git status --short .env。
  if (name === "git") return !["check-ignore", "status", "ls-files"].includes(args[0] ?? "")
  // 只看属性的程序可以过。
  if (!COPIES.has(name)) return !HARMLESS.has(name)
  // 复制、移动、链接、安装：去掉选项和它们的值、重定向，剩下的都是路径。其中有含密钥的 .env 时，每个路径都得是 .env 文件或模板，
  // 例：cp .env.example .env、mv .env .env.bak 可以过，cp .env /tmp/x、ln -s .env /tmp/e 不行；只动模板的（cp .env.example config/）也可以过。
  const paths: string[] = []
  for (let i = 0; i < args.length; i++) {
    const arg = args[i]
    if (/^\d*[<>]&\d+$/.test(arg) || /^\d*[<>]+\S/.test(arg)) continue
    if (/^\d*[<>]+$/.test(arg)) { i++; continue }
    if (arg.startsWith("-")) { i += VALUE[name]?.includes(arg) ? 1 : 0; continue }
    paths.push(arg)
  }
  return paths.some((path) => ENV_FILE.test(path)) && paths.some((path) => !ENV_FILE.test(path) && !TEMPLATE.test(path))
}

/** 这次操作会不会把密钥带给模型（见文件头第 3 条）：会时返回给模型看的原因，不会时返回 undefined。
 * shell 的资源是拆好的命令，逐条看（exposes）；别的操作（read、grep、edit、write）的资源、metadata.path 是路径，点到含密钥的 .env 就拒绝。
 */
function refusal(action: string, resources: unknown, metadata: unknown): string | undefined {
  const items = Array.isArray(resources) ? resources.filter((item): item is string => typeof item === "string") : []
  if (action === "shell") return items.some(anyExposes) ? REFUSAL_SHELL : undefined
  const record = metadata && typeof metadata === "object" ? (metadata as Record<string, unknown>) : {}
  const paths = [...items, record.path, record.filePath].filter((item): item is string => typeof item === "string")
  return paths.some((path) => SECRET.test(path)) ? REFUSAL_FILE : undefined
}

/** metadata.studio 的形状由 Studio 后端定义，插件只原样转交。 */
type Studio = Record<string, unknown>

/** Studio 内部接口的响应：成功时带 result（给模型）和可选的 card（给界面），失败时带 error（给模型看的原因）。 */
type Reply = { ok: true; result?: unknown; card?: unknown; text?: string } | { ok: false; error: string }

export default Plugin.define({
  id: "studio",
  setup: async (ctx) => {
    // 会话编号 → 最近一次提问带的草稿；会话编号 → 最近一次提问的用户消息编号（工具里的"本轮"就指它）。
    const drafts = new Map<string, Studio>()
    const turns = new Map<string, string>()

    /** 向 Studio 的内部接口发一次调用；接口不通时抛错，由 OpenCode 记成这次工具调用的错误。 */
    async function call(path: string, body: Record<string, unknown>): Promise<Reply> {
      if (!url || !token) throw new Error("Studio 工具接口未配置：启动 OpenCode 服务时需要 STUDIO_TOOL_URL 和 STUDIO_TOOL_TOKEN")
      const response = await fetch(url + path, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify(body),
      })
      const data = (await response.json().catch(() => null)) as Reply | null
      if (!response.ok || !data) throw new Error(`Studio 工具接口没有正常响应（HTTP ${response.status}）`)
      return data
    }

    await ctx.session.hook("prompt", (event) => {
      const studio = event.metadata?.studio
      if (studio && typeof studio === "object") drafts.set(event.sessionID, studio as Studio)
      turns.set(event.sessionID, event.messageID)
    })

    // 例：写下三步计划后自动压缩，模型下一步可能只拿到摘要，没有 todowrite 的原始参数。
    // 只在 OpenCode 的插件存储里保留本会话尚未结束的清单，界面仍然以对话中的成功调用为准。
    const planKey = (session: string) => `plan:${session}`
    await ctx.tool.hook("execute.after", async (event) => {
      if (event.agent !== "studio" || event.tool !== "todowrite" || event.status !== "completed") return
      const { todos } = event.input as { todos: { content: string; status: string }[] }
      const key = planKey(event.sessionID)
      if (todos.some(t => t.status === "pending" || t.status === "in_progress")) {
        await ctx.storage.set(key, todos.map(({ content, status }) => ({ content, status })))
      } else await ctx.storage.remove(key)
    })

    // 回退会丢弃一部分成功调用，不能把丢弃的步骤带到新的对话分支里。
    const controller = new AbortController()
    async function forgetPlans() {
      for await (const event of ctx.event.subscribe({ types: ["session.deleted", "session.revert.committed"], signal: controller.signal })) {
        await ctx.storage.remove(planKey(event.data.sessionID))
      }
    }
    void forgetPlans().catch(() => { /* 服务退出时事件流随之关闭。 */ })

    // 密钥在任何模式下都不交给模型：.env 文件不给读、不给改，命令不能把环境变量和密钥变量打印出来（见文件头第 3 条）。
    // agent 文件里也有这两条拒绝规则，但会话上的"完全访问"（前端按用户的选择给会话加上 * → allow）排在 agent 规则之后，会盖过它们；
    // 这里的改判发生在全部规则算完之后，不受顺序影响，对子代理用的其它 agent 同样有效。
    // 例：模型要读 /项目根/.env、用 grep 搜 .env、改 .env，或者执行 env、cat .env、echo $EXA_API_KEY 时，这次操作被拒绝，模型收到原因；
    // .env.example 不含密钥，ls -la .env、cp .env.example .env 这类不读内容的命令也不受影响。
    await ctx.permission.hook("evaluate", (event) => {
      const reason = refusal(event.action, event.resources, event.metadata)
      if (reason) {
        event.effect = "deny"
        event.message = reason
      }
    })

    await ctx.session.hook("context", async (event) => {
      // 题面解读只依据用户消息里的材料，不给它任何工具。
      if (event.agent === "preview") {
        for (const name of Object.keys(event.tools)) delete event.tools[name]
        return
      }
      // 联网统一走 Exa 的 MCP 工具（env_studio/opencode.json 里登记的 exa 服务），子代理也一样。
      // OpenCode 内置的 websearch、webfetch 和它等价，而内置搜索有次数限制，所以这两个不交给模型。
      // 在这里删除而不是写 deny 规则：会话选了"完全访问"时，会话规则排在 agent 规则之后，deny 会被 * → allow 盖掉。
      for (const name of ["websearch", "webfetch"]) delete event.tools[name]
      // 有成功的原始调用时直接读它，只有压缩移走了调用时才补入清单，避免每一步都重复发送。
      if (event.agent === "studio" && !event.messages.some(message => message.role === "tool" &&
        message.content.some(part => part.name === "todowrite" && part.result.type !== "error"))) {
        const todos = await ctx.storage.get(planKey(event.sessionID))
        if (Array.isArray(todos) && todos.length) {
          event.system.push({ type: "text", text: "以下是本会话上次成功保存的工作计划，仅作进度记录。结合最新要求接续未完成的步骤，用 todowrite 更新同一份清单。\n" + JSON.stringify(todos) })
        }
      }
      // drafts 只存在内存里：服务重启后是空的，这时从会话里最近一条带草稿的用户消息恢复它。
      let studio = drafts.get(event.sessionID)
      if (!studio) {
        for (const message of [...event.messages].reverse()) {
          const found = message.metadata?.studio
          if (found && typeof found === "object") {
            drafts.set(event.sessionID, found as Studio)
            studio = found as Studio
            break
          }
        }
      }
      if (!studio) return
      // 总览模式没有当前题目：改草稿、建分支这两个工具针对的是当前题目，这次请求里不给模型。
      // mode 是 "build" 的是并入总览之前的构建模式，只有旧页面还会发，同样对待。
      if (studio.mode === "overview" || studio.mode === "build") {
        for (const name of ["adam_propose_patch", "adam_create_branch"]) delete event.tools[name]
      }
      let text: string
      try {
        const reply = await call("/context", { studio, session: event.sessionID })
        text = reply.ok ? (reply.text ?? "") : `当前环境暂时读不到：${reply.error}`
      } catch (error) {
        text = `当前环境暂时读不到：${error instanceof Error ? error.message : String(error)}`
      }
      if (text) event.system.push({ type: "text", text })
    })

    /** 每个 adam_* 工具共用的执行过程：带上当前会话的草稿转给 Studio，结果分成 content（给模型）和 metadata.studio（给界面）。 */
    async function run(name: string, args: unknown, sessionID: string) {
      const studio = drafts.get(sessionID)
      if (!studio) {
        return { content: JSON.stringify({ status: "error", message: "当前会话没有题包草稿。请让用户在 Studio 里打开一道题后重新提问。" }) }
      }
      const reply = await call(`/tools/${name}`, { studio, args, session: sessionID, turn: turns.get(sessionID) })
      if (!reply.ok) return { content: JSON.stringify({ status: "error", message: reply.error }) }
      const card = reply.card === undefined ? {} : { metadata: { studio: reply.card } }
      return { content: JSON.stringify(reply.result ?? {}), ...card }
    }

    const Changes = Schema.Record(Schema.String, Schema.Unknown)
    /** 多选一的参数。OpenCode 运行时的 effect 里 Schema.Literal 只认第一个值，所以写成 Literal 的联合。 */
    const oneOf = (...values: string[]) => Schema.Union(values.map(value => Schema.Literal(value)))
    // 指定题目或评测的参数：总览模式下由模型给出（没有当前题目）；本题模式下题目固定，后端不接受它们。
    // 这是一个普通的对象（两个参数的 schema），展开进各工具的 input 里；直接写成 Schema.Struct 再取字段要依赖库的内部结构。
    const Target = { benchmark: Schema.optional(Schema.String), task_id: Schema.optional(Schema.String) }
    const scoped = "本题模式看当前题目；总览模式要同时给出 benchmark 和 task_id。"
    /** 给参数写一句说明：说明进发给模型的参数定义（JSON Schema 的 description），模型据此判断怎么填；不写时它只看得到参数名。 */
    const described = <S extends Schema.Top>(schema: S, description: string): S => schema.annotate({ description })
    /** 整数参数。不直接给 Schema.Number 加说明：它展开成几种取值的并集，说明挂不到数字那一支上，会丢；整数这一支留得住。 */
    const count = (description: string) => described(Schema.Int, description)
    // 评测类工具的可选参数，与评测中心的请求字段一致；省略的项由 Studio 按评测的声明补默认值，可以选哪些先用 adam_get_evaluation_options 查。
    // 例：总览模式下只评题集里的两道题是 {benchmark: "<评测>", target: "suite", tasks: ["<题号>", "<题号>"]}，tasks 里写题号，不写分支编号。
    const Plan = Schema.Struct({
      benchmark: Schema.optional(described(Schema.String,
        "评测的标识（adam_list_benchmarks 列出的 benchmark）。本题模式省略，就是当前题目所在的评测；总览模式必须给出。")),
      target: Schema.optional(described(oneOf("task", "suite"),
        "评谁：task 是当前打开的这道题，只在本题模式下可用；suite 是题集。省略时本题模式按 task，总览模式按 suite。")),
      scope: Schema.optional(described(oneOf("original", "branch", "both"),
        "对照范围：original 只评原题，branch 只评分支，both 两者对照。省略时本题模式评当前草稿的分支，题集沿用评测中心的请求，再不然按评测的声明。")),
      model: Schema.optional(described(Schema.String,
        "被测模型的标识（adam_get_evaluation_options 列出的 models 里的 id）。省略时用评测声明的第一个模型。")),
      harness: Schema.optional(described(Schema.String,
        "执行框架的标识（adam_get_evaluation_options 列出的 harness）。省略时用评测声明的第一个框架。")),
      revision: Schema.optional(described(Schema.String,
        "执行框架的版本（adam_get_evaluation_options 列出的 commit，前 12 位即可）。省略时用基线版本。")),
      repeats: Schema.optional(count("每道题重复几次，不超过 adam_get_evaluation_options 列出的 repeats_max；省略时按评测的声明。")),
      concurrency: Schema.optional(count("同时跑几道题，不超过 adam_get_evaluation_options 列出的 concurrency_max；省略时按评测的声明。")),
      tasks: Schema.optional(described(Schema.Array(Schema.String),
        "只在按题集评测（target=suite）时用：点名题集里的哪几道题，写题号（adam_list_tasks 列出的 task_id），至少 1 个、不设上限；不写分支编号，分支由 Studio 按题集里这道题对应的分支来选。" +
        "省略时是题集的全部题目。")),
      suite: Schema.optional(described(Schema.String,
        "题集的 id（adam_get_evaluation_options 列出的 suites 里的 id）。省略时沿用评测中心的请求，再不然取评测发布的第一个题集。")),
      overrides: Schema.optional(described(Schema.Struct({
        timeout_sec: Schema.optional(count("单题时限，单位秒。")),
        output_tokens: Schema.optional(count("输出上限，单位 token。")),
        context_window: Schema.optional(count("上下文窗口，单位 token。")),
        reasoning_effort: Schema.optional(described(Schema.String, "推理强度，可取的值见 adam_get_evaluation_options 列出的 budget.efforts。")),
      }), "手动指定的预算，留空的项由评测的声明取值；可调的范围见 adam_get_evaluation_options 列出的 budget.limits。")),
    })

    await ctx.tool.transform((tools) => {
      // 能力展示是只读入口，两种模式都能打开；不依赖某个评测或当前草稿。
      tools.add({
        name: "adam_show_guide",
        options: { codemode: false },
        description: "用户问助手能做什么、如何上手、想看能力和执行效果时，展示带截图与示例问法的助手能力卡。",
        input: Schema.Struct({}),
        execute: async () => ({ content: "已展示助手能力卡，用户可点开查看各项能力、效果截图和示例问法。" }),
      })
      tools.add({
        name: "adam_get_task",
        options: { codemode: false },
        description: "读取一道题目：评测、题号、标题、说明、父分支、相对基线的变化和评分可比性。full 为 true 时附完整的公开题面。" + scoped,
        input: Schema.Struct({ full: Schema.optional(Schema.Boolean), ...Target }),
        execute: async (args, context) => run("get_task", args, context.sessionID),
      })
      tools.add({
        name: "adam_get_parameters",
        options: { codemode: false },
        description: "读取一道题目的生效参数、每个参数的取值与约束（含依赖和冲突）、预设和锁定项。提出参数修改前先查它。" + scoped,
        input: Schema.Struct({ ...Target }),
        execute: async (args, context) => run("get_parameters", args, context.sessionID),
      })
      tools.add({
        name: "adam_list_branches",
        options: { codemode: false },
        description: "列出一道题目的分支：编号、创建时间和修改摘要。" + scoped,
        input: Schema.Struct({ ...Target }),
        execute: async (args, context) => run("list_branches", args, context.sessionID),
      })
      tools.add({
        name: "adam_get_results",
        options: { codemode: false },
        description: "查询一个批次的进度与成绩：每道题的状态和每次试次的得分、是否通过、超时或出错，以及已完成几道、正在跑哪些题。" +
          "给出 batch 时看这一个批次；不给时看最近一个匹配的批次（scope 为 all 看整个工作区，为 task 看一道题：本题模式是当前题目，总览模式要给出 benchmark 和 task_id）。" +
          "结果里每道题的 index 和每次试次的 trial 是 adam_get_trajectory 用来点名的下标。",
        input: Schema.Struct({ scope: Schema.optional(oneOf("task", "all")), batch: Schema.optional(Schema.String), ...Target }),
        execute: async (args, context) => run("get_results", args, context.sessionID),
      })
      tools.add({
        name: "adam_list_runs",
        options: { codemode: false },
        description: "列出评测批次的历史，最新的在前，每行带状态、进度和成绩；running 为 true 时只列还没结束的批次。本题模式默认看当前题目所在的评测，总览模式默认看全部评测，可用 benchmark 限定。",
        input: Schema.Struct({ benchmark: Schema.optional(Schema.String), running: Schema.optional(Schema.Boolean), limit: Schema.optional(Schema.Number) }),
        execute: async (args, context) => run("list_runs", args, context.sessionID),
      })
      tools.add({
        name: "adam_get_trajectory",
        options: { codemode: false },
        description: "读一次试次的完整轨迹：题目、模型的思考和回复、每次工具调用的参数和结果，按发生顺序每句一行、带编号。" +
          "给出 batch 时读某个批次里的一道题的一次试次（case 是题目下标、trial 是试次下标，从 0 数，不给是 0）。" +
          "轨迹长时分页：结果里的 next 不是 null 就用 from=next 接着读；某一句末尾写着省略了多少字时，用 from 指到这一句、把 clip 调大再看全。" +
          "给出 trace_id 时看一道题的历史试次的摘要（adam_list_trajectories 列出的编号）。本题模式下都不给时看用户本轮附加的轨迹，没有附加时提示用户先附加。",
        input: Schema.Struct({
          batch: Schema.optional(Schema.String), case: Schema.optional(count("题目下标，从 0 数。")), trial: Schema.optional(count("试次下标，从 0 数。")),
          trace_id: Schema.optional(Schema.String),
          from: Schema.optional(count("这一页从第几句开始，从 0 数；不给是 0。接着读下一页时填上一次结果里的 next。")),
          count: Schema.optional(count("这一页最多读几句；不给就装到一页为止。")),
          clip: Schema.optional(count("每段文字最多显示多少字符，超过的截断并注明省略了多少；想看全某一句就调大它。")),
        }),
        execute: async (args, context) => run("get_trajectory", args, context.sessionID),
      })
      tools.add({
        name: "adam_list_trajectories",
        options: { codemode: false },
        description: "列出一道题的历史试次（最新的 20 个）：轨迹编号、时间、分支和得分。" + scoped,
        input: Schema.Struct({ ...Target }),
        execute: async (args, context) => run("list_trajectories", args, context.sessionID),
      })
      tools.add({
        name: "adam_get_evaluation_options",
        options: { codemode: false },
        description: "查看一个评测可以怎么配置，准备评测前先查它：题集，以及每个执行框架下可选的模型、对照范围、版本、重复与并发的上限和可调的预算（本题模式看当前题目所在的评测，总览模式用 benchmark 指定）。" +
          "评测中心里这一批的选题看 current（题集、题数、是否本批调整）：用户确认过题单卡，它的 tasks 就大于 0；没有 current 或 tasks 为 0 说明这一批还没有选题。suites 里的「当前题单」是空壳，它的 tasks 跟着 current 走。",
        input: Schema.Struct({ benchmark: Schema.optional(Schema.String) }),
        execute: async (args, context) => run("get_evaluation_options", args, context.sessionID),
      })
      tools.add({
        name: "adam_get_capabilities",
        options: { codemode: false },
        description: "查看一个评测支持的能力、助手可用的工具清单和评测中心当前的请求（总览模式用 benchmark 指定评测）。",
        input: Schema.Struct({ benchmark: Schema.optional(Schema.String) }),
        execute: async (args, context) => run("get_capabilities", args, context.sessionID),
      })
      tools.add({
        name: "adam_list_benchmarks",
        options: { codemode: false },
        description: "列出项目里已接入的全部评测：标识、展示名、题量、能否提交评测、支持的能力和用到它的执行框架。跨评测的问题先用它。",
        input: Schema.Struct({}),
        execute: async (args, context) => run("list_benchmarks", args, context.sessionID),
      })
      tools.add({
        name: "adam_list_harnesses",
        options: { codemode: false },
        description: "列出执行框架：标识、展示名、登记名，以及每个评测在该框架下声明的模型。",
        input: Schema.Struct({}),
        execute: async (args, context) => run("list_harnesses", args, context.sessionID),
      })
      tools.add({
        name: "adam_list_tasks",
        options: { codemode: false },
        description: "列出题目：评测、题号、标题、说明和参数个数。给出 benchmark 时只列这个评测的题目。",
        input: Schema.Struct({ benchmark: Schema.optional(Schema.String) }),
        execute: async (args, context) => run("list_tasks", args, context.sessionID),
      })
      tools.add({
        name: "adam_propose_patch",
        options: { codemode: false },
        description: "提交一项参数修改：changes 是要改的参数和新值。校验通过后留下一张待确认的参数对比卡，用户确认后才应用到草稿。",
        input: Schema.Struct({ changes: Changes }),
        execute: async (args, context) => run("propose_patch", args, context.sessionID),
      })
      tools.add({
        name: "adam_create_branch",
        options: { codemode: false },
        description: "只在用户要求把当前草稿保存为新分支时，准备创建确认卡，等用户命名并确认。目的是评测或加入题集时改用 adam_prepare_evaluation 或 adam_edit_suite。",
        input: Schema.Struct({}),
        execute: async (args, context) => run("create_branch", args, context.sessionID),
      })
      tools.add({
        name: "adam_prepare_evaluation",
        options: { codemode: false },
        description: "准备一次评测，留下待确认的评测卡片，用户确认后才提交。先查 adam_get_evaluation_options 看这个评测能选什么。" +
          "评当前打开的这道题用 target=task（只在本题模式下可用），评题集用 target=suite；题集、框架、模型、对照范围、版本、重复与并发和预算覆盖都可以点名，省略的项由 Studio 按评测的声明补齐。" +
          "总览模式必须给出 benchmark；只评题集里的几道题时用 tasks 点名题号。草稿还没有对应分支时，先返回创建确认卡，用户创建后自动继续。",
        input: Plan,
        execute: async (args, context) => run("prepare_evaluation", args, context.sessionID),
      })
      tools.add({
        name: "adam_edit_suite",
        options: { codemode: false },
        description: "准备调整评测题单：target=task 把当前这道题的分支加入题集（只在本题模式下可用），target=suite 编辑整套题集（suite 指定是哪个题集，tasks 点名题集里的哪几道题，写题号）。" +
          "总览模式必须给出 benchmark。草稿还没有对应分支时，先返回创建确认卡，用户创建后自动继续。" +
          "这张卡片确认后，调整留在评测中心里（界面上叫「本批调整」），之后用 adam_prepare_evaluation（target=suite，不再点名 tasks）留评测卡就能启动。",
        input: Plan,
        execute: async (args, context) => run("edit_suite", args, context.sessionID),
      })
      tools.add({
        name: "adam_stop_evaluation",
        options: { codemode: false },
        description: "准备停止一个还在运行的评测批次（batch 是批次编号），留下一张待确认的卡片。批次已经结束或不存在时只返回一句说明。",
        input: Schema.Struct({ batch: Schema.String }),
        execute: async (args, context) => run("stop_evaluation", args, context.sessionID),
      })
      tools.add({
        name: "adam_connect_benchmark",
        options: { codemode: false },
        description: "接入项目内尚未注册的评测。不带参数时准备接入卡片，由用户在确认卡上选择题库（目录是标准文本题的布局时才能这样直接登记）。" +
          "给出 benchmark（benchmarks/ 下的目录名）时返回这个评测接入到哪一步、还差什么：接入带专用运行时的评测时按 .opencode/skills/connect-benchmark 先写适配器并放进 env_interface/adapters/（放进去就算登记），再用它确认进度；放进去之后 Studio 会自己加载，不用重启服务，它列出待办时就照着改，待办清空才算接入完成。" +
          "接入不改随版本更新的公共文件（env_interface/registry.py、tools/metrics.py、configs/pricing.yaml），本地改过它们更新时就会冲突：采集器放 tools/collectors/，模型单价写 configs/pricing.local.yaml。" +
          "待办里还有本机设置缺的项（容器网关、代理、网段）：它们只写在 configs/machine.toml 里，缺了就请用户按 configs/machine.example.toml 填写，不要把地址写进代码或评测配置。" +
          "待办的最后是评测中心这一段：每道题要有基线分支、要有一套现成的题集，待办清空就是打开评测中心能直接评这个评测。",
        input: Schema.Struct({ benchmark: Schema.optional(Schema.String) }),
        execute: async (args, context) => run("connect_benchmark", args, context.sessionID),
      })
    })
    return () => controller.abort()
  },
})
