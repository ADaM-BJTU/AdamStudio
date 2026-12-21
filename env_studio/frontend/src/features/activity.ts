import type { ToolPart } from './conversation'

/** 工具在"操作步骤"里的中文名；没列出的工具直接显示它的名字。 */
export const toolNames: Record<string, string> = {
  adam_show_guide: '查看助手能力', read: '读取', write: '写入', edit: '修改', shell: '执行命令', grep: '搜索', glob: '查找文件', list: '列出目录', webfetch: '访问网页', websearch: '联网搜索',
  exa_web_search_exa: '联网搜索', exa_web_fetch_exa: '访问网页',
  subagent: '子代理', skill: '加载技能', question: '提问', adam_get_task: '读取任务', adam_get_parameters: '读取参数', adam_list_branches: '列出分支',
  adam_get_results: '查询成绩', adam_get_trajectory: '读取轨迹', adam_get_capabilities: '查询评测能力', adam_propose_patch: '提交参数建议',
  adam_create_branch: '准备创建分支', adam_prepare_evaluation: '准备评测', adam_edit_suite: '准备调整题集', adam_connect_benchmark: '准备接入评测',
  adam_list_runs: '列出评测批次', adam_list_trajectories: '列出历史试次', adam_get_evaluation_options: '查看评测可选项', adam_stop_evaluation: '准备停止评测',
  adam_list_benchmarks: '列出评测', adam_list_harnesses: '列出执行框架', adam_list_tasks: '列出题目', todowrite: '更新计划',
}
/** 一组工具参数里最能说明它做了什么的一项：按这个顺序找到的第一个参数；字符串原样给出，字符串列表一行一个，其余转成 JSON。 */
export function brief(input: Record<string, unknown>): string {
  for (const key of ['command', 'path', 'file_path', 'filePath', 'pattern', 'query', 'url', 'urls', 'description', 'name', 'task', 'agent', 'changes', 'batch', 'benchmark', 'id']) {
    const value = input[key]
    if (value === undefined) continue
    if (typeof value === 'string') return value
    return Array.isArray(value) && value.every(item => typeof item === 'string') ? value.join('\n') : JSON.stringify(value)
  }
  return ''
}

/** 一次工具调用在"操作步骤"里显示的那句话：取最能说明它做了什么的一个参数（见 brief）。 */
export function briefOf(part: ToolPart): string {
  return brief(part.state.input ?? {})
}
