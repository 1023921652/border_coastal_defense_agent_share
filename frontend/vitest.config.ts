// vitest 配置（独立于 vite.config.ts，仅测试用）
//
// 设计：
// - environment: jsdom（DOM API 可用）
// - globals: true（describe/it/expect 全局可用，无需 import）
// - alias '@/': 测试文件内 import '@/stores/xxx' 走 src 别名
// - include: test/ 目录下所有 *.test.ts / *.spec.ts（与 src/ 隔离，
//   vue-tsc -p tsconfig.app.json 不再检查测试文件，业务代码类型检查更干净）
import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath } from 'node:url'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    include: ['test/**/*.test.ts', 'test/**/*.spec.ts'],
  },
})
