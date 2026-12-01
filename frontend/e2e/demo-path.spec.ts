// The whole Dec 7 demo path (Phase 7), end to end on the real stack, in live mode (npm run test:e2e)
// and demo mode (npm run test:e2e:demo): sign in -> dashboard -> Connect mySAU (cached in demo
// mode) -> build by hand with a conflict warning -> ask Flow -> watch its real progress -> save
// Flow's draft -> reload -> the schedule is still there. Flow calls the real Gemini (a few calls).
// The test cleans up after itself: the schedule it saves is deleted and the draft emptied.
import { expect, test, type Page } from '@playwright/test'

const DEMO = process.env.E2E_MODE === 'demo'

async function signIn(page: Page, user: string) {
  await page.goto('/')
  await page.getByLabel(/username or email/i).fill(user)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
}

async function nav(page: Page, name: string) {
  await page.locator('nav').getByRole('button', { name }).first().click()
}

async function addCourse(page: Page, code: string, section?: string) {
  await page.getByPlaceholder('Search courses…').fill(code)
  const card = page.locator('article.builder-course', { has: page.locator('.course-code', { hasText: code }) }).first()
  await expect(card).toBeVisible({ timeout: 15_000 })
  if (section) {
    const select = card.getByLabel(/available section/i)
    const option = select.locator('option', { hasText: new RegExp(`^Section ${section} `) })
    await select.selectOption(await option.getAttribute('value') ?? '')
  }
  await card.getByRole('button', { name: /add to schedule/i }).click()
}

test('the demo path, start to finish', async ({ page }) => {
  test.setTimeout(240_000)
  const timings: Record<string, number> = {}

  // Connect mySAU: in demo mode it opens no browser and says the saved data is used. In live mode
  // it would open a real SAU sign-in, which a test can't do, so the modal is opened and cancelled.
  await signIn(page, '5')
  await page.locator('.sidebar').getByText('New Student').first().click()
  await page.getByText('My Profile').first().click()
  await page.getByRole('button', { name: 'Connect mySAU' }).click()
  const dialog = page.getByRole('dialog', { name: 'Connect mySAU' })
  await expect(dialog).toContainText('never sees or stores your password')
  if (DEMO) {
    await dialog.getByRole('button', { name: 'Open SAU sign-in' }).click()
    await expect(dialog).toContainText('Demo mode: Flowsaic is using the course schedule already saved')
    await dialog.getByRole('button', { name: 'Done' }).click()
  } else {
    await dialog.getByRole('button', { name: 'Cancel' }).click()
  }
  await expect(dialog).toBeHidden()
  await page.request.post('/api/auth/logout')

  // Dashboard, as Andy (user 1).
  await signIn(page, '1')
  await expect(page.getByRole('heading', { level: 1 })).toContainText('Andy')
  if (DEMO) await expect(page.getByText('Demo mode', { exact: true })).toBeVisible()

  // Build by hand: CSCI 4203 and MATH 3043 section 002 overlap (MW 14:10), and Andy's fixed practice
  // blocks both, so the live checker must warn.
  await nav(page, 'Create Schedule')
  await addCourse(page, 'CSCI 4203')
  await addCourse(page, 'MATH 3043', '002')
  await expect(page.locator('.conflict-warning')).toContainText(/conflict/, { timeout: 15_000 })
  await expect(page.locator('.conflict-warning')).toContainText('overlap')

  // Ask Flow, and watch its real progress before any words arrive.
  await nav(page, 'AI Advisor')
  const asked = Date.now()
  await page.getByRole('button', { name: /Build My Schedule/ }).click()
  await expect(page.getByRole('status').first()).toContainText(/Reading your degree map|Thinking it through/, { timeout: 10_000 })
  timings.firstStatusLine = Date.now() - asked
  await expect(page.getByRole('button', { name: 'Stop Flow’s reply' })).toBeVisible()
  const latest = page.getByLabel('Latest schedule')
  await expect(latest).toBeVisible({ timeout: 120_000 })
  timings.fullReply = Date.now() - asked
  await expect(page.getByRole('button', { name: 'Send' })).toBeVisible()

  // Accept Flow's draft: Save (a draft with conflicts can't be saved, so it must be clean).
  const name = (await latest.locator('strong').first().textContent())?.trim() ?? ''
  const save = latest.getByRole('button', { name: 'Save' })
  await expect(save).toBeEnabled()
  await save.click()
  await expect(latest.getByRole('button', { name: 'Saved' })).toBeVisible({ timeout: 15_000 })

  // Reload: still signed in, and the schedule is still there (from the backend, not the page).
  await page.reload()
  await expect(page.getByRole('heading', { level: 1 })).toContainText('Andy')
  const saved = await (await page.request.get('/api/schedules')).json() as { id: string; name: string; source: string }[]
  const mine = saved.find(s => s.name === name && s.source === 'ai')
  expect(mine, `"${name}" should still be saved after a reload`).toBeTruthy()
  await nav(page, 'Create Schedule')
  await expect(page.getByLabel('Saved schedules')).toContainText(name)

  // Clean up: delete the saved schedule and take the two courses back out of the draft.
  expect((await page.request.delete(`/api/schedules/${mine!.id}`)).status()).toBe(204)
  for (const code of ['CSCI 4203', 'MATH 3043']) {
    await page.getByPlaceholder('Search courses…').fill(code)
    const remove = page.locator('article.builder-course', { has: page.locator('.course-code', { hasText: code }) })
      .first().getByRole('button', { name: /remove/i })
    if (await remove.isVisible()) await remove.click()
  }
  test.info().annotations.push({ type: 'timings (ms)', description: JSON.stringify(timings) })
  console.log(`[${DEMO ? 'demo' : 'live'} mode] Flow first status line ${timings.firstStatusLine} ms, full reply ${timings.fullReply} ms`)
})
