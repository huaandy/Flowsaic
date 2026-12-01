// Every error the UI can show is a sentence for a student, never a code, JSON or a stack trace.
import { describe, expect, it } from 'vitest'
import { ApiError } from './client'
import { friendlyError } from './errors'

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
