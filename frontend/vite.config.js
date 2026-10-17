import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [react()],
  
  server: {
    // Development server configuration
    host: '0.0.0.0',
    port: 5173,
    strictPort: false,
    watch: {
      // Polling is opt-in for normal development and is enabled by
      // start-dev.sh so constrained Linux containers do not exhaust inotify.
      usePolling: process.env.VITE_USE_POLLING === 'true',
      interval: 1000,
    },
    
    // Proxy API requests to backend during development
    proxy: {
      '/api': {
        target: process.env.VITE_API_BASE_URL || 'http://localhost:8000',
        changeOrigin: true,
        rewrite: (path) => path, // Keep the path as is
      },
    },
  },
  
  build: {
    // Production build configuration
    outDir: 'dist',
    sourcemap: false,
    minify: 'terser',
    terserOptions: {
      compress: {
        drop_console: true,
        drop_debugger: true,
      },
    },
  },
  
  // Environment variables
  define: {
    __API_BASE_URL__: JSON.stringify(process.env.VITE_API_BASE_URL || 'http://localhost:8000'),
  },
})
