import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 助手用的模型和推理档位不在这里注入：它们是 Studio 托管的 OpenCode 服务的配置，前端运行时从服务读取（src/api/opencode.ts）。
export default defineConfig({
  plugins: [react()],
  build: { rollupOptions: { input: ['index.html', 'assistant-guide/index.html'] } },
  // 本地开发时把两类请求都转给 Studio 后端：/api 是 Studio 自己的接口，/opencode 是它转发给 OpenCode 服务的接口。
  server: { proxy: { '/api': 'http://127.0.0.1:8765', '/opencode': 'http://127.0.0.1:8765' } },
})
