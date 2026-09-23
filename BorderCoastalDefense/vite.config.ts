import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 宿主页配置：与 frontend(vite.config.ts) 同构，仅端口不同。
// '/v1' 与 '/api' 反代到 backend:8000 —— SDK 与宿主的全部出网流量
// （axios REST / 两条 SSE fetch / voice WebSocket）都走这两个前缀，
// 同源部署零 CORS、生产环境 nginx 照抄同构即可。
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5174,
    proxy: {
      // OpenAI 兼容端点：后端原生路由是 /v1/...（无 /api 前缀），直接反代
      '/v1': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        // /api/v3/voice/session 是 WebSocket：代理需显式透传协议升级
        ws: true,
      },
    },
  },
})
