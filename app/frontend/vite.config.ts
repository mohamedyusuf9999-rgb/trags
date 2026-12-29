import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Local-only development: Vite binds to loopback and proxies /api to the
// FastAPI backend. Production serves the built dist/ from FastAPI itself.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2020',
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': 'http://127.0.0.1:8765',
    },
  },
});
