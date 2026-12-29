import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

const API = 'http://127.0.0.1:4100'

export default defineConfig({
  plugins: [vue()],
  // The policy of the API accepts only files, and not data inside of the code.
  build: { assetsInlineLimit: 0 },
  server: {
    host: '127.0.0.1',
    // Only for `npm run dev`. The API refuses other addresses, so it sees its own.
    proxy: {
      '/api': {
        target: API,
        changeOrigin: true,
        configure: (proxy) => proxy.on('proxyReq', (request) => request.setHeader('Origin', API)),
      },
    },
  },
  test: { environment: 'jsdom', include: ['tests/*.test.ts'], setupFiles: ['tests/setup.ts'], restoreMocks: true },
})
