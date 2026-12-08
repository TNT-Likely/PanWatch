import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

export default defineConfig(({ mode }) => {
  // 后端联调地址：默认 :8000（Docker/常规本地），端口冲突时设 VITE_API_TARGET 覆盖，
  // 例如 VITE_API_TARGET=http://127.0.0.1:8010 pnpm dev
  const apiTarget = loadEnv(mode, '.', '').VITE_API_TARGET || 'http://127.0.0.1:8000'
  return {
    plugins: [react()],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src'),
        '@panwatch/api': path.resolve(__dirname, './packages/api/src'),
        '@panwatch/base-ui': path.resolve(__dirname, './packages/base-ui/src'),
        '@panwatch/biz-ui': path.resolve(__dirname, './packages/biz-ui/src'),
      },
    },
    server: {
      host: '0.0.0.0',
      port: 5183,
      strictPort: true,
      proxy: {
        '/api': apiTarget,
      },
    },
  }
})
