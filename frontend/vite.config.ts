import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// During development the dashboard runs on :5173 and talks to the backend on :8000.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: { chunkSizeWarningLimit: 1000 },
  server: {
    proxy: {
      '/api': 'http://localhost:8000',
      '/instinct-feed': 'http://localhost:8000',
    },
  },
})
