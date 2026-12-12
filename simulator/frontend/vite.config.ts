import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// Dev proxy target. Default = the real simulator backend. For UI work without the backend:
//   npm run mock            (starts mock on :8011)
//   SIM_API_TARGET=http://localhost:8011 npm run dev
const target = process.env.SIM_API_TARGET || 'http://localhost:8001'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3001,
    strictPort: true,
    host: true,
    proxy: {
      '/api': { target, changeOrigin: true },
      '/ws': { target: target.replace(/^http/, 'ws'), ws: true, changeOrigin: true },
    },
  },
  build: { chunkSizeWarningLimit: 2500, sourcemap: false },
  test: { environment: 'node', include: ['src/**/*.test.ts'] },
})
