// A crash in any page shows a calm message with a Reload button, never a blank page or a trace.
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ErrorBoundary } from './ErrorBoundary'

afterEach(cleanup)

function Broken(): never {
  throw new Error('TypeError at Dashboard.tsx:42 secret detail')
}

describe('ErrorBoundary', () => {
  it('replaces a crashed page with a human message', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    render(<ErrorBoundary><Broken /></ErrorBoundary>)
    const alert = screen.getByRole('alert')
    expect(alert.textContent).toContain('Something went wrong on this page')
    expect(alert.textContent).not.toMatch(/TypeError|Dashboard\.tsx|secret/)
    expect(screen.getByRole('button', { name: 'Reload Flowsaic' })).toBeTruthy()
  })

  it('renders the page normally when nothing breaks', () => {
    render(<ErrorBoundary><p>Dashboard</p></ErrorBoundary>)
    expect(screen.getByText('Dashboard')).toBeTruthy()
  })
})
