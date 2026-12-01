// The one hook every live task uses (Phase 3): it streams a task's events from the backend and
// keeps them as state the page can render. Flow's reply uses it now; Connect mySAU in Phase 4.
// Every status line it holds came from a real backend step; nothing here makes progress up.
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, notifyUnauthorized } from '../api/client'
import { streamEvents } from '../api/stream'
import type { ApiLiveEvent } from '../api/types'

export type LiveStep = { id: string; label: string; status: 'active' | 'done' | 'failed'; kind?: string; data?: Record<string, unknown> }
export type LiveState<T> = {
  status: 'idle' | 'running' | 'complete' | 'stopped' | 'error'
  steps: LiveStep[]
  retries: { n: number; label: string }[]
  text: string
  result: T | null
  error: ApiError | null
  slow: boolean
}

export const IDLE: LiveState<never> = { status: 'idle', steps: [], retries: [], text: '', result: null, error: null, slow: false }
const RUNNING: LiveState<never> = { ...IDLE, status: 'running' }

/** Fold one backend event into the state. Pure, so it's tested on its own. */
export function reduceLive<T>(state: LiveState<T>, event: ApiLiveEvent): LiveState<T> {
  switch (event.type) {
    case 'step_started':
      return {
        ...state,
        // A reset step (Flow re-checking the catalog) drops the text it streamed before.
        text: event.reset ? '' : state.text,
        steps: [...state.steps.filter(step => step.id !== event.id), { id: event.id, label: event.label, status: 'active', kind: event.kind }],
      }
    case 'step_done': {
      const { type: _type, id, ok, ...data } = event
      // A step can finish under a new name ("Waiting for you to sign in…" -> "Signed in").
      const label = typeof data.label === 'string' ? data.label : undefined
      return { ...state, steps: state.steps.map(step => step.id === id ? { ...step, label: label ?? step.label, status: ok ? 'done' : 'failed', data } : step) }
    }
    case 'retry':
      return { ...state, retries: [...state.retries, { n: event.n, label: event.label }] }
    case 'token':
      return { ...state, text: state.text + event.text }
    case 'error':
      return { ...state, status: 'error', error: new ApiError(0, event.code) }
    case 'complete':
      return { ...state, status: 'complete', result: event.result as T }
    default:
      return state
  }
}

export const SLOW_AFTER_MS = 20_000

/** run(path, body) streams one task and resolves with its final state; stop() cancels it (the
 * backend notices the closed stream and stops working). The partial state is kept on stop. */
export function useLiveProgress<T>(slowAfterMs = SLOW_AFTER_MS) {
  const [state, setState] = useState<LiveState<T>>(IDLE)
  const current = useRef<LiveState<T>>(IDLE)
  const controller = useRef<AbortController | null>(null)
  const slowTimer = useRef<number | undefined>(undefined)

  const update = useCallback((next: LiveState<T>) => {
    current.current = next
    setState(next)
  }, [])

  const run = useCallback(async (path: string, body: unknown): Promise<LiveState<T>> => {
    controller.current?.abort()
    const abort = new AbortController()
    controller.current = abort
    update(RUNNING)
    // An honest elapsed-time note ("Still working…") for long replies. It never claims progress.
    window.clearTimeout(slowTimer.current)
    slowTimer.current = window.setTimeout(() => {
      if (current.current.status === 'running') update({ ...current.current, slow: true })
    }, slowAfterMs)
    try {
      await streamEvents(path, body, event => update(reduceLive(current.current, event)), abort.signal)
      if (current.current.status === 'running') update({ ...current.current, status: 'error', error: new ApiError(0, 'network_error') })
    } catch (error) {
      if (abort.signal.aborted) update({ ...current.current, status: 'stopped' })
      else update({ ...current.current, status: 'error', error: error instanceof ApiError ? error : new ApiError(0, 'network_error') })
    } finally {
      window.clearTimeout(slowTimer.current)
      if (controller.current === abort) controller.current = null
    }
    // The session ended mid-task (an error event, not an HTTP 401): same as any 401, back to sign-in.
    const ended = current.current.error
    if (ended && ended.status === 0 && ended.code === 'not_authenticated') notifyUnauthorized()
    return current.current
  }, [slowAfterMs, update])

  const stop = useCallback(() => controller.current?.abort(), [])
  const reset = useCallback(() => update(IDLE), [update])

  useEffect(() => () => { controller.current?.abort(); window.clearTimeout(slowTimer.current) }, [])
  return { state, run, stop, reset }
}
