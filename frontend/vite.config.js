import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The bundle is served by FastAPI at /app/, so every asset URL is absolute
// under that base. In development, `npm run dev` proxies the API to the
// uvicorn process so the console talks to the real backend, never to mock data.
export default defineConfig({
  base: '/app/',
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8000',
      '/ws': { target: 'ws://127.0.0.1:8000', ws: true },
      '/health': 'http://127.0.0.1:8000',
      '/ready': 'http://127.0.0.1:8000',
      '/metrics': 'http://127.0.0.1:8000',
      '/livez': 'http://127.0.0.1:8000',
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
});
