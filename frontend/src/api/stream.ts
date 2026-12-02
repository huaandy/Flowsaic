// Live progress over Server-Sent Events (Phase 3). One reader for every long task: Flow's
// streamed reply (POST /ai/advisor/stream) now, Connect mySAU in Phase 4. It uses fetch, not
// EventSource, because Flow's request has a JSON body; the wire format is the same.
import { ApiError, errorFrom, notifyUnauthorized } from './client'
import type { ApiLiveEvent } from './types'

const BASE = '/api'

/** Split SSE text into events. Returns the parsed events and the unfinished remainder. */
export function parseSse(buffer: string): { events: ApiLiveEvent[]; rest: string } {
  const blocks = buffer.split(/\r?\n\r?\n/)
  const rest = blocks.pop() ?? ''
  const events: ApiLiveEvent[] = []
  for (const block of blocks) {
    let type = ''
    const data: string[] = []
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith(':')) continue // a keepalive comment
      if (line.startsWith('event:')) type = line.slice(6).trim()
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''))
    }
    if (!type || !data.length) continue
    try {
      events.push({ type, ...JSON.parse(data.join('\n')) } as ApiLiveEvent)
    } catch {
      // A malformed event is skipped; the final `complete` still carries the whole result.
    }
  }
  return { events, rest }
}

/** POST a JSON body (or GET, with no body) and call onEvent for each event until the stream ends.
 * Throws ApiError for a refused request (401, 422, 429...) or a broken connection, and the
 * AbortError when stopped. Flow POSTs its message; Connect mySAU GETs its task's events. */
export async function streamEvents(path: string, body: unknown, onEvent: (event: ApiLiveEvent) => void, signal: AbortSignal) {
  const get = body === undefined
  let response: Response
  try {
    response = await fetch(BASE + path, get
      ? { method: 'GET', credentials: 'include', signal, headers: { Accept: 'text/event-stream' } }
      : { method: 'POST', credentials: 'include', signal, headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' }, body: JSON.stringify(body) })
  } catch (error) {
    if (signal.aborted) throw error
    throw new ApiError(0, 'network_error')
  }
  if (!response.ok || !response.body) {
    let data: Record<string, unknown> = {}
    try {
      data = await response.json()
    } catch {
      data = {}
    }
    if (response.status === 401) notifyUnauthorized()
    throw errorFrom(response.status, data)
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      const parsed = parseSse(buffer + decoder.decode(value, { stream: true }))
      buffer = parsed.rest
      parsed.events.forEach(onEvent)
    }
  } catch (error) {
    if (signal.aborted) throw error
    throw new ApiError(0, 'network_error')
  }
  parseSse(buffer + decoder.decode() + '\n\n').events.forEach(onEvent)
}
