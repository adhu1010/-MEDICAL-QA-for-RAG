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
    // Production build configuration (esbuild is built into Vite 5)
    outDir: 'dist',
    sourcemap: false,
    minify: 'esbuild',
  },
  
  // Environment variables
  define: {
    __API_BASE_URL__: JSON.stringify(process.env.VITE_API_BASE_URL || ''),
  },
})
