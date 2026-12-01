import { defineConfig } from 'vitest/config'

// Unit tests (2026-12-01, the client's first). jsdom because the sanitizer
// parses HTML with the browser's own DOMParser. No app plugins: the tests
// import plain modules.
export default defineConfig({
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.ts'],
  },
})
