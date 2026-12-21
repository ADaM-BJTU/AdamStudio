/**
 * 环境反馈插件：在工具执行的节点上接入环境的行为。
 *
 * 题面不变，分支靠 /root/opencode.json 里的 options 决定本次启用哪些反馈点：
 *   mode = off             环境不参与（原题）
 *   mode = observe         工具返回的末尾多一段观测：列出与这次动作相关的环境事实
 *   mode = sync            这次动作触发联动：环境把关联处改好，并在返回里列出改了什么
 *   mode = disturb         这次动作触发障碍：环境改动产出的文件，不告诉模型
 *   mode = disturb-notify  同 disturb，改动后在返回的末尾说明改了什么
 *   mode = mislead         乱报信息：和 observe 走同一条通道（工具返回的末尾多一段），但内容是错的
 * 前三个是帮模型的档位，中间两个是加障碍的档位，最后一个是加难度的档位。
 * 每道题的逻辑在 ./tasks/<题号>.ts 里导出一个 rules，本文件只负责通用调度。
 * mislead 档下题目的规则在 observe() 里给出那条错的信息：错的内容取自考点或技能点名的常见错误，模型要靠题面、数据和自己掌握的方法识破。
 * 规则本身只有题目自己的 plugin.ts，判分和障碍的规则不进容器。
 *
 * 各档位都接在工具执行后（execute.after）：改动的是这次动作产出的文件，文件要先写出来。
 * 钩子出错时只写日志，工具原本的结果照常返回给模型。
 *
 * 运行位置与安装：本文件在智能体的容器里由 OpenCode 作为插件加载，不在宿主机上运行。
 * 交互层（env_interface/layers/interaction.py 的 install_plugin）生成分支时把本目录复制到分支的 environment/<子目录>/plugin/，
 *   把题目的 plugin.ts 放到 plugin/tasks/<题号>/，并在分支的 opencode.json 里登记
 * {"package": "/opt/env-feedback/plugin", "options": {"task": "<题号>", "mode": "<档位>"}}；镜像构建时把整个目录
 * 复制到容器的 /opt/env-feedback，opencode.json 复制到 /root/opencode.json。以分支
 * econ-detrending-correlation-hard-final 为例，它登记的 options 是
 * {"task": "econ-detrending-correlation", "mode": "mislead"}。
 * 容易混淆的两个目录名：装本插件的目录叫 env-plugin（容器内是 /opt/env-feedback）；分支的 env-feedback/ 目录里
 * 放的是宿主机执行器 runtime/distorber.py 用的 rule.py、fx-policy 和哨兵 watch.sh，那些不归本插件管。
 */
import { Plugin } from "@opencode/plugin"
import type { Tool } from "@opencode/schema/tool"

import type { Rule } from "./type.ts"

/** 全部档位。
 * modeOf 用它判断 options.mode 是不是合法值。
 */
const MODES = ["off", "observe", "sync", "disturb", "disturb-notify", "mislead"] as const
/** 档位的类型：MODES 里的一项。 */
type Mode = (typeof MODES)[number]

/** 题号到该题规则集的映射。
 * 每题的规则在 plugin/tasks/<题号>/plugin.ts，由 SkillsBenchTask.feedback 复制进来。
 */
async function rulesOf(task: string): Promise<readonly Rule[]> {
  return (await import(`./tasks/${task}/plugin.ts`)).rules as readonly Rule[]
}

/** options.mode 缺省为 off。 */
function modeOf(options: Record<string, unknown>): Mode {
  const value = options.mode
  return MODES.includes(value as Mode) ? (value as Mode) : "off"
}

/** 把一段文字追加到工具返回的末尾；空串不追加，工具返回保持原样。 */
function appendText(result: { content?: string | readonly Tool.Content[] }, text: string): void {
  if (!text) return
  const item: Tool.Content = { type: "text", text }
  if (typeof result.content === "string") result.content = result.content + "\n\n" + text
  else if (Array.isArray(result.content)) result.content = [...result.content, item]
  else result.content = [item]
}

/**
 * 运行记录：每执行一次规则，往 /logs/agent/env-feedback.jsonl 追加一行（时间、档位、规则、给出了说明还是出了错）。
 * /logs/agent 由 BenchFlow 挂到宿主机的运行目录，运行结束后可以直接看。
 * OpenCode 进程的 stderr 没有人读，console.error 的输出看不到，所以自己留痕。
 * 写不了就算了，不影响工具返回。
 * 在评测输出里它位于每个试次目录的 agent/ 下，一行长这样（SkillsBench 的一次 mislead 运行）：
 * {"time":"2026-12-07T05:48:28.944Z","event":"loaded","task":"energy-market-pricing","mode":"mislead",
 *  "rules":["market-conventions","result-written"]}
 */
const TRACE = "/logs/agent/env-feedback.jsonl"
let traceSink: Bun.FileSink | undefined
function trace(entry: Record<string, unknown>): void {
  try {
    // 追加写：Bun.write 对已有的文件是覆盖，会抹掉之前的行。
    traceSink ??= Bun.file(TRACE).writer()
    traceSink.write(JSON.stringify({ time: new Date().toISOString(), ...entry }) + "\n")
    traceSink.flush()
  } catch {
    // 记录写不进去时不影响工具返回。
  }
}

export default Plugin.define({
  id: "skillsbench.env-feedback",
  /**
   * 插件入口。
   * ctx.options 就是 opencode.json 里登记的 options（task、mode）。
   * mode 为 off 或这道题没有规则时不注册任何钩子；否则先记一行 loaded，再在 execute.after 上挂一个钩子。
   */
  async setup(ctx) {
    const options = ctx.options as Record<string, unknown>
    const task = typeof options.task === "string" ? options.task : ""
    const mode = modeOf(options)
    // 档位关闭时不注册钩子。
    if (mode === "off") return
    const rules = await rulesOf(task)
    if (rules.length === 0) return

    // 插件加载成功也记一行：运行结束后能确认插件确实启动了，而不是没有加载。
    trace({ event: "loaded", task, mode, rules: rules.map((rule) => rule.id) })

    // 各档位都在工具执行后做：改动的是这次动作产出的文件，文件要先写出来。
    await ctx.tool.hook("execute.after", async (event) => {
      if (event.status !== "completed") return
      for (const rule of rules) {
        if (rule.trigger.tool !== event.tool) continue
        const input = event.input as Record<string, unknown>
        // 规则自己判断这次调用是否命中：例如目标文件在这次调用后是新写出的。
        if (!rule.trigger.test(input)) continue
        try {
          // 障碍档只对带 disturb 方法的规则生效；这次没加上障碍时不给说明，只留记录。
          if (mode === "disturb" || mode === "disturb-notify") {
            if (!rule.disturb) continue
            const { did, note } = await rule.disturb(input)
            // disturb 档改了也不说；disturb-notify 档把说明接在工具返回的末尾。
            if (did) appendText(event.result, mode === "disturb-notify" ? note : "")
            trace({ event: "rule", mode, rule: rule.id, result: did ? (mode === "disturb-notify" ? "noted" : "disturbed") : "silent" })
            continue
          }
          const note = mode === "sync" ? await rule.sync(input) : await rule.observe(input)
          appendText(event.result, note ?? "")
          trace({ event: "rule", mode, rule: rule.id, result: note ? "noted" : "silent" })
        } catch (error) {
          trace({ event: "rule", mode, rule: rule.id, result: "error", error: String(error), stack: (error as Error)?.stack })
        }
      }
    })
  },
})
