// End-to-end tests (Playwright) against the real app: Vite on 8443 and FastAPI on 8000, both on
// this laptop only. Playwright starts them if they aren't running (and reuses them if they are);
// the database must be up (start.cmd or `docker compose up -d`).
import { defineConfig } from '@playwright/test'

const isWindows = process.platform === 'win32'

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: 'http://localhost:8443',
    // Windows always has Edge, so no browser download is needed; elsewhere use Playwright's
    // Chromium (`npx playwright install chromium` once). E2E_BROWSER_CHANNEL overrides it.
    channel: process.env.E2E_BROWSER_CHANNEL ?? (isWindows ? 'msedge' : undefined),
    trace: 'off', // traces can hold page content; this app's pages hold student records
    screenshot: 'off',
    video: 'off',
  },
  webServer: [
    {
      command: 'uv run fastapi run app/main.py --host 127.0.0.1 --port 8000',
      cwd: '../backend',
      url: 'http://127.0.0.1:8000/health',
      // A test run must never start the hour-long public scrape that a stale startup would.
      env: { PUBLIC_REFRESH_ON_STARTUP: 'false' },
      reuseExistingServer: true,
      timeout: 60_000,
    },
    {
      command: 'npm run dev',
      url: 'http://localhost:8443',
      reuseExistingServer: true,
      timeout: 60_000,
    },
  ],
})
