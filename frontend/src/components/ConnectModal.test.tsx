// The Connect mySAU modal (Phase 4): one-sentence intro, real steps from the backend, a plain
// sentence and Try again for every failure, and partial results that say what's missing.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { syncedAgo } from '../pages/ProfilePage'
import { ConnectModal, connectCodeText, summarize } from './ConnectModal'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const sse = (...events: string[]) => new Response(events.join(''), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
const ev = (type: string, data: object) => `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`

/** POST /me/connect-mysau answers `started`; the events stream answers `stream`. */
function backend(started: object, stream?: Response) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.includes('/events/') ? stream! : new Response(JSON.stringify(started), { status: 202 })))
}

function open(onFinished = vi.fn()) {
  render(<ConnectModal onClose={vi.fn()} onFinished={onFinished} />)
  fireEvent.click(screen.getByRole('button', { name: 'Open SAU sign-in' }))
  return onFinished
}

describe('ConnectModal', () => {
  it('explains in one sentence, as an accessible dialog', () => {
    render(<ConnectModal onClose={vi.fn()} onFinished={vi.fn()} />)
    const dialog = screen.getByRole('dialog', { name: 'Connect mySAU' })
    expect(dialog.getAttribute('aria-modal')).toBe('true')
    expect(dialog.textContent).toContain('never sees or stores your password')
  })

  it('shows the real steps, then everything loaded', async () => {
    backend({ runs: [], task_id: 't1' }, sse(
      ev('step_started', { id: 'sign_in', label: 'Waiting for you to sign in to mySAU…' }),
      ev('step_done', { id: 'sign_in', ok: true, label: 'Signed in' }),
      ev('step_started', { id: 'sections', label: 'Fetching this term’s course schedule…' }),
      ev('step_done', { id: 'sections', ok: true }),
      ev('complete', { result: { runs: { sections: { ok: true, code: null }, audit: { ok: true, code: null } } } }),
    ))
    const onFinished = open()
    expect(await screen.findByText('Loaded this term’s course schedule and your degree audit.')).toBeTruthy()
    expect(screen.getByText('Fetching this term’s course schedule…')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Done' })).toBeTruthy()
    expect(onFinished).toHaveBeenCalledWith(expect.objectContaining({ ok: true, anyLoaded: true }))
    const [, init] = vi.mocked(fetch).mock.calls[1]
    expect(init?.method).toBe('GET')
  })

  it('saves what worked and says what is missing, with Try again', async () => {
    backend({ runs: [], task_id: 't2' }, sse(ev('complete', { result: { runs: {
      sections: { ok: true, code: null }, audit: { ok: false, code: 'layout_changed' } } } })))
    open()
    const message = await screen.findByText(/Loaded this term’s course schedule\. Didn’t finish: your degree audit/)
    expect(message.textContent).toContain('looked different')
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy()
  })

  it.each([['login_timeout', 'timed out'], ['window_closed', 'window was closed'], ['network', 'Wi-Fi']])(
    'a %s failure gets a plain sentence and Try again', async (code, words) => {
      backend({ runs: [], task_id: 't3' }, sse(ev('step_started', { id: 'sign_in', label: 'Waiting…' }), ev('error', { code })))
      open()
      await waitFor(() => expect(screen.getByText(new RegExp(words))).toBeTruthy())
      expect(screen.getByText(new RegExp(words)).textContent).not.toContain(code)
      expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy()
    })

  it('in demo mode opens nothing and says why', async () => {
    backend({ runs: [], demo_mode: true, task_id: null })
    const onFinished = open()
    expect(await screen.findByText(/Demo mode: Flowsaic is using the course schedule already saved/)).toBeTruthy()
    expect(vi.mocked(fetch).mock.calls).toHaveLength(1) // no events stream
    expect(onFinished).toHaveBeenCalledWith(expect.objectContaining({ anyLoaded: false }))
  })

  it('a connect already running is explained, not raw', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: 'connect_already_running' }), { status: 409 })))
    open()
    expect(await screen.findByText(/already running/)).toBeTruthy()
  })
})

describe('connect wording', () => {
  it('every code is a sentence, never the code itself', () => {
    for (const code of ['login_timeout', 'window_closed', 'signed_out', 'network', 'layout_changed', 'connect_failed', null]) {
      expect(connectCodeText(code)).not.toMatch(/_/)
    }
  })

  it('summarizes partial results', () => {
    expect(summarize({ runs: { sections: { ok: false, code: 'network' } } })).toEqual(
      { ok: false, anyLoaded: false, message: 'Didn’t finish: this term’s course schedule. The connection to mySAU dropped. Check the Wi-Fi and try again.' })
  })

  it('says how long ago the data was synced', () => {
    const now = Date.parse('2026-12-01T03:00:00Z')
    expect(syncedAgo(null, now)).toBe('never')
    expect(syncedAgo('2026-12-01T02:59:40Z', now)).toBe('just now')
    expect(syncedAgo('2026-12-01T02:55:00Z', now)).toBe('5 minutes ago')
    expect(syncedAgo('2026-11-30T23:00:00Z', now)).toBe('4 hours ago')
    expect(syncedAgo('2026-11-28T03:00:00Z', now)).toBe('3 days ago')
  })
})
