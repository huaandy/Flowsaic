// Every error the UI can show is a sentence for a student, never a code, JSON or a stack trace.
import { describe, expect, it } from 'vitest'
import { ApiError } from './client'
import { connectErrorText, friendlyError } from './errors'

const CODES = [
  'network_error', 'server_error', 'not_authenticated', 'invalid_credentials', 'invalid_request',
  'schedule_has_conflicts', 'schedule_not_found', 'section_not_found', 'section_not_in_term', 'term_not_found',
  'term_not_supported', 'course_not_found', 'event_not_found', 'too_many_events', 'invalid_credit_range',
  'gemini_model_not_set', 'ai_unavailable', 'rate_limited', 'connect_already_running', 'student_not_found', 'pdf_unavailable',
]

describe('friendlyError', () => {
  it.each(CODES)('%s has a plain-language message', code => {
    const message = friendlyError(new ApiError(400, code))
    expect(message).not.toContain(code)
    expect(message).not.toMatch(/[{}<>]|Traceback|Error:/)
    expect(message.length).toBeGreaterThan(10)
  })

  it('falls back for unknown codes and non-API errors', () => {
    expect(friendlyError(new ApiError(500, 'something_new'))).toBe('Something went wrong. Try again.')
    expect(friendlyError(new TypeError('x is undefined'), 'Could not load your schedule.')).toBe('Could not load your schedule.')
  })
})

describe('connectErrorText', () => {
  it.each([
    ['login_timeout', 'timed out'],
    ['open_mysau failed (Error: page_closed)', 'window was closed'],
    ['interrupted: the server stopped', 'restarted'],
    ['audit_export:start failed (Error: network)', 'Wi-Fi'],
    ['audit_export:academics_link failed (Error: link_not_found)', 'looked different'],
    ['sections_import: the export has unexpected columns', 'looked different'],
    ['something we never saw', 'Try again'],
    [null, 'Try again'],
  ])('%s becomes a sentence, never the raw code', (raw, words) => {
    const text = connectErrorText(raw)
    expect(text).toContain(words)
    expect(text).not.toMatch(/_|\(|Error:|failed/)
  })
})
