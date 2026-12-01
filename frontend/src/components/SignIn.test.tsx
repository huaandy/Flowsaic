// The prototype sign-in form: friendly errors and no double submits.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { SignIn } from './SignIn'

afterEach(cleanup)

function fill(username: string) {
  fireEvent.change(screen.getByLabelText(/username or email/i), { target: { value: username } })
}

describe('SignIn', () => {
  it('keeps Sign in disabled until a username is typed', () => {
    render(<SignIn onSignIn={vi.fn()} signedOutNote={false} />)
    const button = screen.getByRole('button', { name: 'Sign in' }) as HTMLButtonElement
    expect(button.disabled).toBe(true)
    fill('1')
    expect(button.disabled).toBe(false)
  })

  it('signs in with the trimmed username', async () => {
    const onSignIn = vi.fn(async () => {})
    render(<SignIn onSignIn={onSignIn} signedOutNote={false} />)
    fill('  1 ')
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await waitFor(() => expect(onSignIn).toHaveBeenCalledWith('1', ''))
  })

  it.each([
    ['invalid_credentials', 'Flowsaic account'],
    ['network_error', 'reach Flowsaic'],
    ['server_error', 'Sign-in failed. Try again.'],
  ])('shows a friendly message for %s', async (code, text) => {
    render(<SignIn onSignIn={vi.fn(async () => { throw new ApiError(400, code) })} signedOutNote={false} />)
    fill('9')
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain(text)
    expect(alert.textContent).not.toContain(code)
  })

  it('says welcome back after a sign-out', () => {
    render(<SignIn onSignIn={vi.fn()} signedOutNote />)
    expect(screen.getByRole('heading').textContent).toBe('Welcome back')
  })
})
