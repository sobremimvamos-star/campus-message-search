import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

/**
 * 开发时：Vite 跑在 5173，通过 proxy 把 /api 转发到后端 8000。
 *
 * 为什么用 proxy 而不是直连 http://127.0.0.1:8000：
 *   1. 前端代码里只写相对路径 /api/xxx，打包后由 FastAPI 同源提供，无需改代码
 *   2. 绕开 CORS（虽然后端也开了，但少一层配置少一个出错点）
 *   3. 生产环境（pywebview 里）同源，行为和开发完全一致
 */
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // 打包后由 FastAPI 静态托管，资源走相对路径
    assetsDir: 'assets',
    sourcemap: false,
  },
})
