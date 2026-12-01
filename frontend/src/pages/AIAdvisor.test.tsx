// Flow's live reply on the AI Advisor page (Phase 3): real steps before the first words, a skeleton
// card while a draft is checked, the filled card once it validates, and Stop.
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ApiProposal } from '../api/types'
import { IDLE, type LiveState } from '../hooks/useLiveProgress'
import { AIAdvisor, type AdvisorMessage } from './AIAdvisor'

afterEach(cleanup)

const PROPOSAL: ApiProposal = {
  name: 'Spring 2027: no Fridays', explanation: 'Keeps your mornings free.', term_id: 't', credits: 6, section_ids: ['a'],
  sections: [{ id: 'a', code: 'CSCI 4203', section_number: '001', title: 'Database Design', credits: 3, days: 'MW', start_time: '14:10', end_time: '15:30', instructor: 'Pat Doe', location: null, seats_open: 4, capacity: 30 }],
  conflicts: [], warnings: [],
} as unknown as ApiProposal

function page(live: Partial<LiveState<unknown>>, overrides: { onStop?: () => void; messages?: AdvisorMessage[]; loading?: boolean } = {}) {
  const state = { ...IDLE, status: 'running' as const, ...live }
  render(<AIAdvisor messages={overrides.messages ?? [{ role: 'user', text: 'Build me 15 hours' }]} loading={overrides.loading ?? true} live={state}
    studentName="Andy Hua" onSend={vi.fn()} onStop={overrides.onStop ?? vi.fn()} onNew={vi.fn()} onSaveProposal={vi.fn(async () => null)} onOpenProposal={vi.fn()} />)
}

describe('AIAdvisor live reply', () => {
  it('shows the real steps, in an ARIA live region, before any words', () => {
    page({ steps: [{ id: 'record', label: 'Reading your degree map…', status: 'done' }, { id: 'gemini-1', label: 'Thinking it through…', status: 'active' }] })
    const region = screen.getByRole('status')
    expect(region.getAttribute('aria-live')).toBe('polite')
    expect(within(region).getByText('Reading your degree map…')).toBeTruthy()
    expect(within(region).getByText('Thinking it through…')).toBeTruthy()
    expect(screen.queryByText(/Flow is thinking… \(this can take/)).toBeNull() // the old canned line is gone
  })

  it('shows retries as their own honest line', () => {
    page({ steps: [{ id: 'tool-1', label: 'Checking for time conflicts…', status: 'failed', kind: 'schedule' }], retries: [{ n: 1, label: 'Retry 1: fixing a conflict with ENGL 1013…' }] })
    expect(screen.getByText('Retry 1: fixing a conflict with ENGL 1013…')).toBeTruthy()
  })

  it('switches to the streamed words once they arrive', () => {
    page({ text: 'Here is a 15-credit draft', steps: [{ id: 'gemini-2', label: 'Putting it together…', status: 'active' }] })
    expect(screen.getByText('Here is a 15-credit draft')).toBeTruthy()
    expect(screen.queryByText('Putting it together…')).toBeNull()
    expect(screen.getByRole('img', { name: 'Flow is writing' })).toBeTruthy()
  })

  it('shows a skeleton card while a draft is checked, then the validated card without buttons', () => {
    page({ steps: [{ id: 'tool-1', label: 'Checking for time conflicts…', status: 'active', kind: 'schedule' }] })
    expect(screen.getByLabelText('Checking a schedule draft')).toBeTruthy()
    cleanup()
    page({ steps: [{ id: 'tool-1', label: 'Checking for time conflicts…', status: 'done', kind: 'schedule', data: { proposal: PROPOSAL } }] })
    expect(screen.queryByLabelText('Checking a schedule draft')).toBeNull()
    expect(screen.getByText('Spring 2027: no Fridays')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull() // buttons come with the final message
  })

  it('has a Stop button instead of Send, and Escape stops too', () => {
    const onStop = vi.fn()
    page({ steps: [] }, { onStop })
    expect(screen.queryByRole('button', { name: 'Send' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Stop Flow’s reply' }))
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onStop).toHaveBeenCalledTimes(2)
  })

  it('shows no timed "still working" note, only the real steps', () => {
    page({ steps: [{ id: 'gemini-1', label: 'Thinking it through…', status: 'active' }] })
    expect(screen.getByText('Thinking it through…')).toBeTruthy()
    expect(screen.queryByText(/Still working/)).toBeNull()
  })

  it('marks a stopped reply and keeps its text', () => {
    page({}, { loading: false, messages: [{ role: 'user', text: 'Plan it' }, { role: 'ai', text: 'Here is a partial', memory: 'Here is a partial', stopped: true }] })
    expect(screen.getByText(/Here is a partial/)).toBeTruthy()
    expect(screen.getByText('Stopped. Send a message to pick up from here.')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy()
  })
})

describe('AIAdvisor saved answers (demo mode)', () => {
  it('says plainly when an answer is a saved one', () => {
    page({}, { loading: false, messages: [{ role: 'user', text: 'Build me about 15 hours' }, { role: 'ai', text: 'Here is a draft.', cached: true }] })
    expect(screen.getByText(/Saved answer: Flow can’t reach its AI service right now/)).toBeTruthy()
  })
})
