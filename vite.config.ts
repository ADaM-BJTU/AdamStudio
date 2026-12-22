import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const isGithubPages = Boolean((globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env?.GITHUB_ACTIONS)

export default defineConfig({
  base: isGithubPages ? '/AdamStudio/' : '/',
  plugins: [react(), tailwindcss()],
  build: { copyPublicDir: false },
})
