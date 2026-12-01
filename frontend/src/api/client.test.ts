// The API client's error handling: every failure becomes an ApiError with a code the UI knows,
// never a raw response body (Phase 1 / AUDIT.md M5).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, onUnauthorized, request } from './client'

/** Make the next fetch answer with this status and body. */
function answer(status: number, body?: unknown) {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body === undefined ? null : JSON.stringify(body), { status })))
}

afterEach(() => {
  vi.unstubAllGlobals()
  onUnauthorized(null)
})

async function failure(promise: Promise<unknown>) {
  try {
    await promise
  } catch (error) {
    return error as ApiError
  }
  throw new Error('expected the request to fail')
}

describe('request', () => {
  it('returns the JSON body on success and calls /api with the session cookie', async () => {
    answer(200, { ok: true })
    await expect(request('GET', '/terms', { query: { limit: 5, empty: '' } })).resolves.toEqual({ ok: true })
    const [url, init] = vi.mocked(fetch).mock.calls[0]
    expect(url).toBe('/api/terms?limit=5')
    expect(init?.credentials).toBe('include')
  })

  it('uses the backend error code', async () => {
    answer(422, { error: 'schedule_has_conflicts', conflicts: [] })
    const error = await failure(request('POST', '/schedules', { body: {} }))
    expect(error).toBeInstanceOf(ApiError)
    expect([error.status, error.code]).toEqual([422, 'schedule_has_conflicts'])
    expect(error.body.conflicts).toEqual([])
  })

  it.each([502, 503, 504])('treats a %i without an error body as the backend being unreachable', async status => {
    answer(status)
    expect((await failure(request('GET', '/me'))).code).toBe('network_error')
  })

  it('maps a bare 500 to server_error and a bare 4xx to request_failed', async () => {
    answer(500)
    expect((await failure(request('GET', '/me'))).code).toBe('server_error')
    answer(418)
    expect((await failure(request('GET', '/me'))).code).toBe('request_failed')
  })

  it('maps a failed fetch (no network) to network_error', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    const error = await failure(request('GET', '/me'))
    expect([error.status, error.code]).toEqual([0, 'network_error'])
  })

  it('sends the user to sign-in on a 401, unless asked to stay quiet', async () => {
    const handler = vi.fn()
    onUnauthorized(handler)
    answer(401, { error: 'not_authenticated' })
    await failure(request('GET', '/me'))
    expect(handler).toHaveBeenCalledTimes(1)
    answer(401, { error: 'invalid_credentials' })
    await failure(request('POST', '/auth/login', { body: {}, quiet401: true }))
    expect(handler).toHaveBeenCalledTimes(1)
  })

  it('returns nothing for a 204', async () => {
    answer(204)
    await expect(request('DELETE', '/schedules/x')).resolves.toBeUndefined()
  })
})
