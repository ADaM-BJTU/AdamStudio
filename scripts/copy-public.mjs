import { cpSync } from 'node:fs'
import { relative } from 'node:path'

// 历史录屏和旧版动态封面只保留在本地。
cpSync('public', 'dist', {
  recursive: true,
  filter: (source) => {
    const [folder] = relative('public', source).split(/[\\/]/)
    return folder !== 'videos'
  },
})
