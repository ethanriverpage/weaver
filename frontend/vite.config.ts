import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig({
  base: '/console/',
  plugins: [react()],
  server: {
    port: 4173,
    proxy: {
      '/health': 'http://127.0.0.1:8000',
      '/auth': 'http://127.0.0.1:8000',
      '/contacts': 'http://127.0.0.1:8000',
      '/sync': 'http://127.0.0.1:8000',
      '/conflicts': 'http://127.0.0.1:8000',
      '/admin': 'http://127.0.0.1:8000',
      '/export': 'http://127.0.0.1:8000',
      '/integrations': 'http://127.0.0.1:8000',
      '/api': 'http://127.0.0.1:8000',
      '/metrics': 'http://127.0.0.1:8000'
    }
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts'
  },
  build: {
    outDir: 'dist'
  }
})
