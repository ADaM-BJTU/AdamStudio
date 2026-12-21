/**
 * 正式工作台的入口，由 index.html 加载。
 *
 * 只做三件事：把界面挂到 index.html 里的 <div id="root"> 上；让动效库不跟随系统的"减少动态效果"设置，
 *   界面上的过渡始终按设计播放；引入全局样式 studio.css 和 dashboard.css（工作台与评测中心的布局、页眉、助手面板都在这两份里）。
 * 界面的组成、数据从哪里来，都写在 App.tsx 里。
 *
 * 地址是 /connect 时画的不是工作台，而是给助手连接模型服务的独立页面（features/Connect.tsx）：
 *   Studio 后端对 /connect 返回的就是这份入口页面（env_studio/backend/main.py），由这里按路径决定画哪一页。
 */
import { createRoot } from 'react-dom/client'
import { MotionConfig } from 'motion/react'
import App from './App'
import { Connect } from './features/Connect'
import './studio.css'
import './dashboard.css'

createRoot(document.getElementById('root')!).render(<MotionConfig reducedMotion="never">
  {location.pathname.replace(/\/+$/, '') === '/connect' ? <Connect /> : <App />}
</MotionConfig>)
