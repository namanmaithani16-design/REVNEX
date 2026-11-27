import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { MemoryRouter, Route, Routes } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../../app/authContext'
import { makeAuth, renderWithAuth } from '../../test/renderWithAuth'
import { LoginPage } from './LoginPage'
import { RegisterPage } from './RegisterPage'

function apiError(status: number, code: string, message: string) {
  return new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
    data: { error: { code, message } },
    status,
    statusText: '',
    headers: {},
    config: { headers: new AxiosHeaders() },
  })
}

const home = <Route path="/" element={<p>Home page</p>} />

describe('LoginPage', () => {
  it('explains why the user was signed out when the session ended', () => {
    render(
      <AuthContext value={makeAuth({ status: 'anonymous', sessionEnded: true })}>
        <MemoryRouter initialEntries={[{ pathname: '/login', state: { sessionEnded: true } }]}>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
          </Routes>
        </MemoryRouter>
      </AuthContext>,
    )
    expect(screen.getByText(/your session has ended/i)).toBeInTheDocument()
  })

  it('shows no session message on a normal visit', () => {
    renderWithAuth(<LoginPage />, { auth: makeAuth({ status: 'anonymous' }), path: '/login' })
    expect(screen.queryByText(/your session has ended/i)).not.toBeInTheDocument()
  })

  it('validates before calling the API', async () => {
    const auth = makeAuth({ status: 'anonymous' })
    renderWithAuth(<LoginPage />, { auth, path: '/login' })

    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(screen.getByText('Email is required.')).toBeInTheDocument()
    expect(screen.getByText('Password is required.')).toBeInTheDocument()
    expect(auth.login).not.toHaveBeenCalled()
  })

  it('signs in and redirects home', async () => {
    const auth = makeAuth({ status: 'anonymous' })
    renderWithAuth(<LoginPage />, { auth, path: '/login', extraRoutes: home })

    await userEvent.type(screen.getByLabelText(/Email/), '  ada@example.com ')
    await userEvent.type(screen.getByLabelText(/^Password/), 'correct horse battery')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(auth.login).toHaveBeenCalledWith('ada@example.com', 'correct horse battery')
    expect(await screen.findByText('Home page')).toBeInTheDocument()
  })

  it('shows the generic API error', async () => {
    const login = vi.fn(() => Promise.reject(apiError(401, 'invalid_credentials', 'Invalid email or password.')))
    renderWithAuth(<LoginPage />, { auth: makeAuth({ status: 'anonymous', login }), path: '/login' })

    await userEvent.type(screen.getByLabelText(/Email/), 'ada@example.com')
    await userEvent.type(screen.getByLabelText(/^Password/), 'wrong password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password.')
  })

  it('toggles password visibility', async () => {
    renderWithAuth(<LoginPage />, { auth: makeAuth({ status: 'anonymous' }), path: '/login' })
    const input = screen.getByLabelText(/^Password/)
    expect(input).toHaveAttribute('type', 'password')
    await userEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(input).toHaveAttribute('type', 'text')
  })
})

describe('RegisterPage', () => {
  it('enforces the password policy and required fields', async () => {
    const auth = makeAuth({ status: 'anonymous' })
    renderWithAuth(<RegisterPage />, { auth, path: '/register' })

    await userEvent.type(screen.getByLabelText(/^Password/), 'short')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    expect(screen.getByText('Use at least 10 characters.')).toBeInTheDocument()
    expect(screen.getByText('First name is required.')).toBeInTheDocument()
    expect(screen.getByText('Organization name must have at least 2 characters.')).toBeInTheDocument()
    expect(auth.register).not.toHaveBeenCalled()
  })

  it('registers with trimmed values', async () => {
    const auth = makeAuth({ status: 'anonymous' })
    renderWithAuth(<RegisterPage />, { auth, path: '/register', extraRoutes: home })

    await userEvent.type(screen.getByLabelText(/First name/), ' Ada ')
    await userEvent.type(screen.getByLabelText(/Last name/), 'Lovelace')
    await userEvent.type(screen.getByLabelText(/Work email/), 'ada@example.com')
    await userEvent.type(screen.getByLabelText(/^Password/), 'a long passphrase 42')
    await userEvent.type(screen.getByLabelText(/Organization name/), ' Analytical Engines ')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    await waitFor(() => {
      expect(auth.register).toHaveBeenCalledWith({
        first_name: 'Ada',
        last_name: 'Lovelace',
        email: 'ada@example.com',
        password: 'a long passphrase 42',
        organization_name: 'Analytical Engines',
      })
    })
    expect(await screen.findByText('Home page')).toBeInTheDocument()
  })

  it('shows a duplicate-email error from the API', async () => {
    const register = vi.fn(() =>
      Promise.reject(apiError(409, 'email_taken', 'An account with this email already exists.')),
    )
    renderWithAuth(<RegisterPage />, { auth: makeAuth({ status: 'anonymous', register }), path: '/register' })
    await userEvent.type(screen.getByLabelText(/First name/), 'Ada')
    await userEvent.type(screen.getByLabelText(/Last name/), 'Lovelace')
    await userEvent.type(screen.getByLabelText(/Work email/), 'ada@example.com')
    await userEvent.type(screen.getByLabelText(/^Password/), 'a long passphrase 42')
    await userEvent.type(screen.getByLabelText(/Organization name/), 'Engines')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('already exists')
  })
})
