// End-to-end tests (Playwright) against the real app, on this laptop only. Playwright starts the
// backend and Vite if they aren't running (and reuses them if they are); the database must be up
// (start.cmd or `docker compose up -d`).
//   npm run test:e2e        live mode: backend 8000, Vite 8443 (reuses a running start.cmd)
//   npm run test:e2e:demo   demo mode (Phase 7): its own DEMO_MODE backend on 8010 and Vite on
//                           8453, so it never collides with a Flowsaic you have open
import { defineConfig } from '@playwright/test'

const isWindows = process.platform === 'win32'
const demo = process.env.E2E_MODE === 'demo'
const backendPort = demo ? 8010 : 8000
const frontendPort = demo ? 8453 : 8443

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: `http://localhost:${frontendPort}`,
    // Windows always has Edge, so no browser download is needed; elsewhere use Playwright's
    // Chromium (`npx playwright install chromium` once). E2E_BROWSER_CHANNEL overrides it.
    channel: process.env.E2E_BROWSER_CHANNEL ?? (isWindows ? 'msedge' : undefined),
    trace: 'off', // traces can hold page content; this app's pages hold student records
    screenshot: 'off',
    video: 'off',
  },
  webServer: [
    {
      command: `uv run fastapi run app/main.py --host 127.0.0.1 --port ${backendPort}`,
      cwd: '../backend',
      url: `http://127.0.0.1:${backendPort}/health`,
      // A test run must never start the hour-long public scrape that a stale startup would.
      env: { PUBLIC_REFRESH_ON_STARTUP: 'false', ...(demo ? { DEMO_MODE: 'true', DEV_PAGES: 'false' } : {}) },
      reuseExistingServer: !demo, // demo mode always gets its own backend, so DEMO_MODE is really on
      timeout: 60_000,
    },
    {
      command: 'npm run dev',
      url: `http://localhost:${frontendPort}`,
      env: { PORT: String(frontendPort), BACKEND_URL: `http://127.0.0.1:${backendPort}` },
      reuseExistingServer: !demo,
      timeout: 60_000,
    },
  ],
})
