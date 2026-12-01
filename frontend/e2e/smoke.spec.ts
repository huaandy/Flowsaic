// End-to-end smoke test of the demo path on the real stack (React -> Vite proxy -> FastAPI -> Postgres).
// Read-only on purpose: it signs in as demo user 1 and looks around, but never saves, so the demo
// data stays as setup.cmd left it. The full save-and-reload path is Phase 7.
import { expect, test } from '@playwright/test'

test('a demo student signs in and reaches the dashboard and catalog', async ({ page }) => {
  await page.goto('/')
  await page.getByLabel(/username or email/i).fill('1')
  await page.getByRole('button', { name: 'Sign in' }).click()

  // Dashboard greets Andy (user 1) by first name.
  await expect(page.getByRole('heading', { level: 1 })).toContainText('Andy')

  await page.getByRole('button', { name: 'Course Catalog' }).first().click()
  await expect(page.locator('.course-code').first()).toBeVisible({ timeout: 15_000 })
})

test('the API never answers with a raw error, and /dev data needs a sign-in', async ({ request }) => {
  const unknown = await request.get('/api/no/such/route')
  expect(unknown.status()).toBe(404)
  expect(await unknown.json()).toEqual({ error: 'not_found' })

  const tables = await request.get('/api/dev/tables/students') // AUDIT.md H2
  expect([401, 404]).toContain(tables.status()) // 401 signed out; 404 when DEV_PAGES=false
})
