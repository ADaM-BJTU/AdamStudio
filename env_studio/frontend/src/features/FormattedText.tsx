/**
 * 把一段 Markdown 渲染成界面里的富文本。
 * 输入都是模型或题库给的自然语言文字：助手的回复（模型服务消息里的文字）、题面预览里的题面原文和中文解读（preview、preview/explanation 接口）。
 * 使用它的有 Assistant、Suggestion、Decision、TaskBrief、TaskPreview。
 *
 * 除标准 Markdown 外还按 GitHub 风格（remark-gfm）解析，模型回复里常见的几种写法都能排出来：
 * - 竖线表格（| 参数 | 原值 | 新值 | 一行加一行 |---|---|---|），排成带边框的表格；
 * - 删除线要用两个波浪线（~~作废~~），单个波浪线（如 ~20%）保持原样；
 * - 任务列表（- [ ] 待办）和脚注（[^1]）。
 *
 * 内容按不可信文字处理，收紧了三处，都是纯展示，不会执行或加载任何东西：
 * - skipHtml：内嵌的 HTML 不解析，当普通文字；
 * - 图片不加载，只显示它的 alt 文字；
 * - 链接只有以 http:// 或 https:// 开头才是可点的，并在新标签页打开（rel="noopener noreferrer"）；其他写法只显示链接文字。
 *      GitHub 风格会把文字里裸写的网址也变成链接，它们同样受这一条约束。
 * 一级、二级标题一律降为 h3，模型回复里的"#"不会在面板里排成大标题。
 * 表格外再套一层 .table-wrap（样式见 studio.css）：表格以所在面板的宽度为限，放不下时先让格子里的字换行；列多到每列都收到最窄还放不下，才在它里面横向滚动。
 */
import { memo } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/**
 * text 是 Markdown 源文。
 * 例：助手解释当前改动时，回复是"相对原题默认值，当前有 2 项改动："，下面每行一项 "数据模式：原题 → 生成分支。"，这里把它排成两段文字。
 * 例：回复里一段 "| 参数 | 原值 |\n|---|---|\n| skill | bundled |" 排成两行两列的表格，外面包着 .table-wrap。
 */
export const FormattedText = memo(function FormattedText({ text }: { text: string }) {
  return <div className="formatted-text"><Markdown
    remarkPlugins={[[remarkGfm, { singleTilde: false }]]} skipHtml components={{
      img: ({ alt }) => <span>{alt}</span>,
      a: ({ href, children }) => href && /^https?:\/\//i.test(href)
        ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
      h1: ({ children }) => <h3>{children}</h3>, h2: ({ children }) => <h3>{children}</h3>,
      table: ({ children }) => <div className="table-wrap"><table>{children}</table></div>,
    }}>{text}</Markdown></div>
})
