// The SSE reader for live progress (Phase 3): it must survive any chunk boundary, skip keepalives,
// and turn refused requests into the usual ApiError codes.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from './client'
import { parseSse, streamEvents } from './stream'

const WIRE = 'id: 1\nevent: step_started\ndata: {"id":"record","label":"Reading your degree map…"}\n\n' +
  ': keepalive\n\n' +
  'id: 2\nevent: token\ndata: {"text":"Hi there.\\nNext line"}\n\n' +
  'id: 3\nevent: complete\ndata: {"result":{"reply":"Hi there."}}\n\n'

/** A fetch Response whose body arrives in the given pieces. */
function streamed(pieces: string[], status = 200) {
  const encoder = new TextEncoder()
  const body = new ReadableStream<Uint8Array>({ start(controller) { pieces.forEach(p => controller.enqueue(encoder.encode(p))); controller.close() } })
  return new Response(body, { status, headers: { 'Content-Type': 'text/event-stream' } })
}

afterEach(() => vi.unstubAllGlobals())

describe('parseSse', () => {
  it('parses whole events and keeps the unfinished rest', () => {
    const { events, rest } = parseSse(WIRE + 'event: token\ndata: {"te')
    expect(events.map(e => e.type)).toEqual(['step_started', 'token', 'complete'])
    expect(events[1]).toEqual({ type: 'token', text: 'Hi there.\nNext line' })
    expect(rest).toBe('event: token\ndata: {"te')
  })

  it('accepts Windows line endings', () => {
    expect(parseSse('event: token\r\ndata: {"text":"x"}\r\n\r\n').events).toEqual([{ type: 'token', text: 'x' }])
  })
})

describe('streamEvents', () => {
  it.each([1, 3, 7, 50])('delivers every event however the bytes are split (%i-byte pieces)', async size => {
    const pieces = WIRE.match(new RegExp(`[\\s\\S]{1,${size}}`, 'g'))!
    vi.stubGlobal('fetch', vi.fn(async () => streamed(pieces)))
    const seen: string[] = []
    await streamEvents('/ai/advisor/stream', { message: 'hi' }, e => seen.push(e.type), new AbortController().signal)
    expect(seen).toEqual(['step_started', 'token', 'complete'])
    const [url, init] = vi.mocked(fetch).mock.calls[0]
    expect(url).toBe('/api/ai/advisor/stream')
    expect(init?.method).toBe('POST')
    expect(init?.credentials).toBe('include')
  })

  it('turns a refused request into an ApiError with the backend code', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: 'rate_limited' }), { status: 429 })))
    await expect(streamEvents('/x', {}, () => {}, new AbortController().signal)).rejects.toMatchObject({ status: 429, code: 'rate_limited' })
  })

  it('treats no connection as network_error, but a Stop as an abort', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    await expect(streamEvents('/x', {}, () => {}, new AbortController().signal)).rejects.toEqual(new ApiError(0, 'network_error'))
    const stop = new AbortController()
    stop.abort()
    vi.stubGlobal('fetch', vi.fn(async () => { throw new DOMException('aborted', 'AbortError') }))
    await expect(streamEvents('/x', {}, () => {}, stop.signal)).rejects.toHaveProperty('name', 'AbortError')
  })
})
