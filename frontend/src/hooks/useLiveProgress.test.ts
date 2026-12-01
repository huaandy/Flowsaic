// The live-progress state machine (Phase 3), and the hook's run/stop against a fake stream.
import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ApiLiveEvent } from '../api/types'
import { IDLE, reduceLive, useLiveProgress, type LiveState } from './useLiveProgress'

const fold = (events: ApiLiveEvent[]) => events.reduce<LiveState<unknown>>(reduceLive, { ...IDLE, status: 'running' })

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

describe('reduceLive', () => {
  it('tracks real steps from started to done or failed', () => {
    const state = fold([
      { type: 'step_started', id: 'record', label: 'Reading your degree map…' },
      { type: 'step_done', id: 'record', ok: true },
      { type: 'step_started', id: 'tool-1', label: 'Checking for time conflicts…', kind: 'schedule' },
      { type: 'step_done', id: 'tool-1', ok: false },
      { type: 'retry', n: 1, label: 'Retry 1: fixing a conflict with ENGL 1013…' },
    ])
    expect(state.steps.map(s => [s.id, s.status, s.kind])).toEqual([['record', 'done', undefined], ['tool-1', 'failed', 'schedule']])
    expect(state.retries).toEqual([{ n: 1, label: 'Retry 1: fixing a conflict with ENGL 1013…' }])
  })

  it('appends tokens, and a reset step clears them', () => {
    let state = fold([{ type: 'token', text: 'It isn’t ' }, { type: 'token', text: 'offered.' }])
    expect(state.text).toBe('It isn’t offered.')
    state = reduceLive(state, { type: 'step_started', id: 'check-catalog', label: 'Double-checking the catalog…', reset: true })
    expect(state.text).toBe('')
  })

  it('a step can finish under a new name', () => {
    const state = fold([{ type: 'step_started', id: 'sign_in', label: 'Waiting for you to sign in to mySAU…' },
      { type: 'step_done', id: 'sign_in', ok: true, label: 'Signed in' }])
    expect(state.steps[0]).toMatchObject({ label: 'Signed in', status: 'done' })
  })

  it('keeps step data, like a validated schedule card', () => {
    const proposal = { name: 'Plan' } as never
    const state = fold([{ type: 'step_started', id: 't', label: 'x', kind: 'schedule' }, { type: 'step_done', id: 't', ok: true, proposal }])
    expect(state.steps[0].data).toEqual({ proposal })
  })

  it('ends on complete or error', () => {
    expect(fold([{ type: 'complete', result: { reply: 'Hi' } }])).toMatchObject({ status: 'complete', result: { reply: 'Hi' } })
    expect(fold([{ type: 'error', code: 'ai_unavailable' }]).error?.code).toBe('ai_unavailable')
  })
})

function sse(events: string[]) {
  return new Response(events.join(''), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
}

describe('useLiveProgress', () => {
  it('runs a stream to its final state', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => sse([
      'event: token\ndata: {"text":"Hello"}\n\n', 'event: complete\ndata: {"result":{"reply":"Hello"}}\n\n'])))
    const { result } = renderHook(() => useLiveProgress<{ reply: string }>())
    let final: LiveState<{ reply: string }> | undefined
    await act(async () => { final = await result.current.run('/ai/advisor/stream', { message: 'hi' }) })
    expect(final?.status).toBe('complete')
    expect(final?.result?.reply).toBe('Hello')
    expect(final?.text).toBe('Hello')
  })

  it('a stream that ends without complete is a network error, never a silent success', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => sse(['event: token\ndata: {"text":"Hel"}\n\n'])))
    const { result } = renderHook(() => useLiveProgress())
    let final: LiveState<unknown> | undefined
    await act(async () => { final = await result.current.run('/x', {}) })
    expect(final?.status).toBe('error')
    expect(final?.error?.code).toBe('network_error')
    expect(final?.text).toBe('Hel')
  })

  it('stop() aborts the request and keeps what arrived', async () => {
    let signal: AbortSignal | undefined
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init: RequestInit) => {
      signal = init.signal ?? undefined
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('event: token\ndata: {"text":"Partial "}\n\n'))
          signal?.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')))
        },
      })
      return new Response(body, { status: 200 })
    }))
    const { result } = renderHook(() => useLiveProgress())
    let pending: Promise<LiveState<unknown>> | undefined
    act(() => { pending = result.current.run('/x', {}) })
    await vi.waitFor(() => expect(result.current.state.text).toBe('Partial '))
    let final: LiveState<unknown> | undefined
    await act(async () => { result.current.stop(); final = await pending })
    expect(signal?.aborted).toBe(true)
    expect(final?.status).toBe('stopped')
    expect(final?.text).toBe('Partial ')
  })

  it('after 20 s it notes that it is still working (an elapsed-time note, not progress)', async () => {
    vi.useFakeTimers()
    let finish: (() => void) | undefined
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream({ start(controller) { finish = () => controller.close() } }), { status: 200 })))
    const { result } = renderHook(() => useLiveProgress())
    act(() => { void result.current.run('/x', {}) })
    expect(result.current.state.slow).toBe(false)
    await act(async () => { vi.advanceTimersByTime(20_001) })
    expect(result.current.state.slow).toBe(true)
    await act(async () => { finish?.() })
  })
})
