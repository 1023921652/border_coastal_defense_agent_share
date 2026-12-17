import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { resolve } from 'node:path'

// 双形态构建：
// - `vite dev` / `vite build`：默认 SPA（独立页面 demo）
// - `vite build --mode lib`：library mode（输出 dist/defense-assistant.[js|css] 供宿主嵌入）
export default defineConfig(({ mode }) => {
  const isLib = mode === 'lib'
  // backend 地址单一来源 .env（VITE_BACKEND_ORIGIN）：dev proxy 反代目标，
  // 改 ip/port 只改 .env 不动代码；src 运行时不消费（运行时 base 走 VITE_API_URL）。
  // 默认 127.0.0.1 而非 localhost：node/vite 优先把 localhost 解析为 IPv6 ::1，
  // backend 常绑 0.0.0.0（仅 IPv4）会导致 proxy 502
  const env = loadEnv(mode, process.cwd(), '')
  const backendOrigin = env.VITE_BACKEND_ORIGIN || 'http://127.0.0.1:8000'

  return {
    // lib 产物面向纯浏览器 <script> 引入：内嵌依赖（pinia/element-plus 等）含裸
    // process.env.NODE_ENV 引用，不替换会在宿主页抛 ReferenceError: process is not
    // defined（SPA 模式 vite 自动注入该 define，lib 模式不会，须显式补）
    define: isLib ? { 'process.env.NODE_ENV': JSON.stringify('production') } : undefined,
    plugins: [
      vue(),
      AutoImport({
        imports: ['vue', 'pinia'],
        // importStyle: false：两个入口均已全量引入 element-plus/dist/index.css，
        // 按需样式链会在 theme.scss 之后重注入 base.css 的 :root 浅色默认，
        // 整体覆盖 theme.scss 的 EP 变量映射（弹窗/下拉曾因此不跟随主题）
        resolvers: [ElementPlusResolver({ importStyle: false })],
        dts: 'src/types/auto-imports.d.ts',
      }),
      Components({
        resolvers: [ElementPlusResolver({ importStyle: false })],
        dts: 'src/types/components.d.ts',
      }),
    ],
    resolve: {
      alias: {
        '@': resolve(__dirname, 'src'),
      },
    },
    server: {
      port: 5173,
      proxy: {
        // OpenAI 兼容端点：后端原生路由是 /v1/...（无 /api 前缀），直接反代
        '/v1': {
          target: backendOrigin,
          changeOrigin: true,
        },
        '/api': {
          target: backendOrigin,
          changeOrigin: true,
          // /api/v3/voice/session 是 WebSocket：代理需显式透传协议升级
          ws: true,
        },
      },
    },
    build: isLib
      ? {
          lib: {
            entry: resolve(__dirname, 'src/app/embed.ts'),
            name: 'DefenseAssistant',
            fileName: () => 'defense-assistant.js',
            formats: ['umd'],
          },
          rollupOptions: {
            // 不打进 bundle：vue / element-plus 走宿主或 CDN
            external: ['vue'],
            output: {
              globals: { vue: 'Vue' },
              assetFileNames: 'defense-assistant.[ext]',
              exports: 'named',
            },
          },
          cssCodeSplit: false,
        }
      : {
          outDir: 'dist-spa',
        },
  }
})
