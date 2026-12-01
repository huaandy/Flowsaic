// Unit tests (Vitest + React Testing Library). Kept apart from vite.config.ts so the Figma Make
// plugins there never run in tests; only React's JSX transform is needed here.
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
    // e2e/ is Playwright's (npm run test:e2e), never Vitest's.
    exclude: ['e2e/**', 'node_modules/**'],
    restoreMocks: true,
  },
})
