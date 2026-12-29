import { defineConfig } from '@vben/vite-config';

import ElementPlus from 'unplugin-element-plus/vite';

export default defineConfig(async () => {
  return {
    application: {},
    vite: {
      plugins: [
        ElementPlus({
          format: 'esm',
        }),
      ],
      server: {
        proxy: {
          // 指控平台（/api/v1/c2/*）与智能体平台（/api/v1/agent/*）直连 backend
          // 业务端点（统一信封，不重写）：
          // 正则键须列在 '/api' 之前——vite proxy 取首个匹配命中即止，
          // 否则被 '/api' 重写吃掉变 /v1/v1/c2 → 404（生产 nginx 须同步等价 location）
          '^/api/v1': {
            changeOrigin: true,
            target: 'http://localhost:8000',
          },
          // 反代到 backend（FastAPI :8000），/api 前缀重写为 /v1：
          // 前端 /api/auth/login → 后端 /v1/auth/login
          '/api': {
            changeOrigin: true,
            rewrite: (path) => path.replace(/^\/api/, '/v1'),
            target: 'http://localhost:8000',
            ws: true,
          },
        },
      },
    },
  };
});
