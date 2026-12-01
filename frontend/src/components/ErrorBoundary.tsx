// The last line of defense (Phase 5): if any page crashes while rendering, the student sees a
// calm message and a button instead of a blank page or a stack trace. The error itself goes to
// the browser console only (type and message), never onto the page.
import { Component, type ErrorInfo, type ReactNode } from 'react'

type State = { crashed: boolean }

export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { crashed: false }

  static getDerivedStateFromError(): State {
    return { crashed: true }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Flowsaic page error:', error.name, error.message, info.componentStack?.split('\n')[1]?.trim())
  }

  render() {
    if (!this.state.crashed) return this.props.children
    return <main className="signed-out-screen"><section className="card login-card" role="alert">
      <span className="eyebrow">FLOWSAIC</span>
      <h1>Something went wrong on this page</h1>
      <p>Your saved schedules and settings are safe. Reload the page to pick up where you left off.</p>
      <button className="primary" onClick={() => window.location.reload()}>Reload Flowsaic</button>
    </section></main>
  }
}
