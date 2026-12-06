import { defineConfig } from 'vite';

const backendPort = Number(process.env.ZAVOZ_BACKEND_PORT || 8765);
if (!Number.isInteger(backendPort) || backendPort < 1 || backendPort > 65535) throw new Error('Invalid local API port');
const backendHost = process.env.ZAVOZ_BACKEND_HOST || '127.0.0.1';
const target = `http://${backendHost}:${backendPort}`;
const proxy = {
  '/api/v1': {target},
  '/organizations': {target},
  '/health': {target},
  '/openapi.json': {target},
};

export default defineConfig({
  server: {proxy, host: '127.0.0.1', port: 5173, strictPort: true},
  preview: {proxy, host: '127.0.0.1', port: 4173, strictPort: true},
  build: {
    chunkSizeWarningLimit: 1100,
    rollupOptions: {output: {manualChunks: {
      maplibre: ['maplibre-gl'],
      charts: ['recharts'],
    }}},
  },
});
