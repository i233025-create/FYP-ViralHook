// Vite settings: the dev server, the build, and the /api proxy to the backend.
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The UI talks to the API through /api on its own origin, so the browser
// treats the session cookies as first-party (no cross-site cookie problems
// between localhost:5173 and 127.0.0.1:8000). The proxy strips /api and tells
// the backend about the prefix, so the refresh cookie gets Path=/api/auth.
// Docker's nginx does the same (Dockerfile.frontend).
//
// Lab PC deployment (deploy/README.md): the built app runs with `vite preview`
// behind `tailscale serve`, so the same proxy is needed there, and the PC's
// Tailscale name (*.ts.net) must be an allowed host (Vite 6 blocks unknown hosts).
// 127.0.0.1, not localhost: Node may resolve localhost to ::1 while uvicorn
// listens on IPv4 only.
const API_TARGET = process.env.VITE_API_TARGET || 'http://127.0.0.1:8000'

const proxy = {
  '/api': {
    target: API_TARGET,
    changeOrigin: false,   // keep the browser's Origin, checked by the backend's CSRF guard
    rewrite: (path) => path.replace(/^\/api/, ''),
    headers: { 'X-Forwarded-Prefix': '/api' },
  },
}

export default defineConfig({
  plugins: [react()],
  server: { proxy },
  preview: {
    proxy,
    host: '127.0.0.1',                                  // reachable only through tailscale serve
    port: 5173,
    strictPort: true,
    allowedHosts: ['.ts.net', 'localhost', '127.0.0.1'],
  },
})
