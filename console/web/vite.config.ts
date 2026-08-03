import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The API is a separate process on :8787. Proxying /api through Vite keeps the
// browser on one origin in development, so there is no CORS story to maintain
// and the production build (served by FastAPI from web/dist) uses the exact
// same relative URLs.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8787',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: true,
  },
})
