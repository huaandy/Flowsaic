// Connect mySAU (Phase 4): a modal that says in one sentence what happens, opens the SAU sign-in,
// then shows the connect's real steps from the backend (the same live layer as Flow). Every
// failure gets a plain sentence and a Retry button; partial results say what's missing.
import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { friendlyError } from '../api/errors'
import { useLiveProgress } from '../hooks/useLiveProgress'
import { LiveProgress } from './LiveProgress'

type Outcome = { runs: Record<string, { ok: boolean; code: string | null }> }
export type ConnectSummary = { ok: boolean; anyLoaded: boolean; message: string }

const WHAT: Record<string, string> = { sections: 'this term’s course schedule', audit: 'your degree audit' }

/** A connect error code (backend app/mysau/run.py) as a sentence for the student. */
export function connectCodeText(code: string | null | undefined) {
  switch (code) {
    case 'login_timeout': return 'The sign-in timed out after 5 minutes. Try again when you’re ready.'
    case 'window_closed': return 'The sign-in window was closed before you finished signing in.'
    case 'signed_out': return 'mySAU signed you out before Flowsaic could load your data. Try again.'
    case 'network': return 'The connection to mySAU dropped. Check the Wi-Fi and try again.'
    case 'layout_changed': return 'mySAU’s pages looked different than Flowsaic expected, so this part couldn’t be read.'
    case 'connect_already_running': return 'A connect is already running. Finish signing in in the SAU window.'
    default: return 'Something went wrong talking to mySAU. Try again in a minute.'
  }
}

/** What the result screen says: everything loaded, some of it, or nothing. */
export function summarize(outcome: Outcome): ConnectSummary {
  const loaded = Object.entries(outcome.runs).filter(([, r]) => r.ok).map(([kind]) => WHAT[kind] ?? kind)
  const missing = Object.entries(outcome.runs).filter(([, r]) => !r.ok)
  const parts = []
  if (loaded.length) parts.push(`Loaded ${loaded.join(' and ')}.`)
  if (missing.length) parts.push(`Didn’t finish: ${missing.map(([kind]) => WHAT[kind] ?? kind).join(' and ')}. ${connectCodeText(missing[0][1].code)}`)
  return { ok: !missing.length, anyLoaded: loaded.length > 0, message: parts.join(' ') }
}

export function ConnectModal({ onClose, onFinished }: { onClose: () => void; onFinished: (summary: ConnectSummary) => void }) {
  const live = useLiveProgress<Outcome>(0)
  const [phase, setPhase] = useState<'intro' | 'running' | 'done'>('intro')
  const [result, setResult] = useState<ConnectSummary | null>(null)
  const firstButton = useRef<HTMLButtonElement>(null)

  useEffect(() => { firstButton.current?.focus() }, [phase])
  useEffect(() => {
    // Escape closes, except while connecting (closing then would hide a sign-in still in progress).
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape' && phase !== 'running') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [phase, onClose])

  const start = async () => {
    setPhase('running')
    setResult(null)
    live.reset()
    try {
      const started = await api.connectMysau()
      if (started.demo_mode) {
        const summary = { ok: true, anyLoaded: false, message: 'Demo mode: Flowsaic is using the course schedule already saved on this laptop, so no sign-in is needed. A degree audit needs a live sign-in; demo students 1–3 show degree progress instead.' }
        setResult(summary); setPhase('done'); onFinished(summary); return
      }
      const final = started.task_id ? await live.run(`/me/connect-mysau/events/${started.task_id}`, undefined) : null
      const summary = final?.status === 'complete' && final.result
        ? summarize(final.result)
        : { ok: false, anyLoaded: false, message: final?.error ? connectCodeText(final.error.code) : connectCodeText(null) }
      setResult(summary)
      onFinished(summary)
    } catch (error) {
      setResult({ ok: false, anyLoaded: false, message: friendlyError(error, connectCodeText(null)) })
    }
    setPhase('done')
  }

  return <div className="modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && phase !== 'running') onClose() }}>
    <section className="event-dialog connect-dialog" role="dialog" aria-modal="true" aria-labelledby="connect-title">
      <div className="event-dialog-head">
        <span className="eyebrow">MYSAU</span>
        <h2 id="connect-title">Connect mySAU</h2>
        <p>A small SAU sign-in window opens where you sign in yourself (Microsoft and Duo), then Flowsaic loads this term’s course schedule and your degree audit; it never sees or stores your password.</p>
      </div>
      {phase === 'running' && <>
        {live.state.steps.length === 0 && <p className="connect-note">Opening the SAU sign-in window…</p>}
        <LiveProgress state={live.state} slowNote="" />
        <p className="connect-note">Keep this page open. The sign-in window closes by itself once you’re signed in.</p>
      </>}
      {phase === 'done' && result && <>
        {live.state.steps.length > 0 && <LiveProgress state={live.state} slowNote="" />}
        <p className={`connect-result ${result.ok ? 'ok' : 'failed'}`} role="status">{result.message}</p>
      </>}
      <div className="event-dialog-actions">
        {phase === 'intro' && <><button className="ghost" onClick={onClose}>Cancel</button><button ref={firstButton} className="primary" onClick={start}>Open SAU sign-in</button></>}
        {phase === 'running' && <button className="ghost" disabled>Connecting…</button>}
        {phase === 'done' && <>{!result?.ok && <button className="ghost" onClick={start}>Try again</button>}<button ref={firstButton} className="primary" onClick={onClose}>{result?.ok ? 'Done' : 'Close'}</button></>}
      </div>
    </section>
  </div>
}
