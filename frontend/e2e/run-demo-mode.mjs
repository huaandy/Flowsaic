// `npm run test:e2e:demo`: the E2E tests against a DEMO_MODE backend (playwright.config.ts reads
// E2E_MODE). A launcher instead of `E2E_MODE=demo playwright test`, which only works in some shells
// (and cross-env would be one more dependency).
import { spawnSync } from 'node:child_process'

const result = spawnSync('npx', ['playwright', 'test', ...process.argv.slice(2)], {
  stdio: 'inherit',
  shell: process.platform === 'win32', // npx is npx.cmd on Windows
  env: { ...process.env, E2E_MODE: 'demo' },
})
process.exit(result.status ?? 1)
