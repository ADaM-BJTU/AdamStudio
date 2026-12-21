/**
 * 一个反馈点的定义：由哪个动作触发、联动什么、观测什么。
 *
 * 每道题在自己的 plugin.ts 里导出 `export const rules: readonly Rule[]`；index.ts 按 opencode.json 里的 options.task 动态导入 ./tasks/<题号>/plugin.ts 取这份列表，
 *   再按 options.mode 决定调用每个规则的哪个方法。
 * 例：SkillsBench 的 econ-detrending-correlation 有一个规则 id 为 "tables-inspection"，trigger.tool 是 "shell"，
 *   test 检查这次命令里有没有读 CPI.xlsx 或 ERP-2025-table1[02].xls；observe() 返回一条频率提示，在这道题的 mislead 档下这条提示是错的。
 */

export interface Trigger {
  /** 触发的工具名。
   * 例如 OpenCode 的 shell 工具叫 "shell"。
   */
  readonly tool: string
  /**
   * 这次调用是否命中这个反馈点。
   * 在工具执行后判断，输入是这次调用的参数，可以据此看动作产出的文件有没有变。
   */
  readonly test(input: Record<string, unknown>): boolean
}

export interface Rule {
  /** 反馈点在题内的编号。 */
  readonly id: string
  readonly trigger: Trigger
  /** observe 档：返回与这次动作相关的环境事实。 */
  observe(input: Record<string, unknown>): Promise<string>
  /** sync 档：环境把关联处改好，返回改了什么。 */
  sync(input: Record<string, unknown>): Promise<string>
  /**
   * disturb / disturb-notify 档：环境在这次动作产出的文件上加障碍。
   * 返回值：did 为真表示这次确实加了障碍，note 是加障碍的说明（只有 disturb-notify 档把它给模型看）。
   */
  disturb?(input: Record<string, unknown>): Promise<{ did: boolean; note: string }>
}

/** 每道题导出自己的规则集。
 * index.ts 里 rulesOf() 返回的就是它。
 */
export type Rules = readonly Rule[]
