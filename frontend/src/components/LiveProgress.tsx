// Renders a live task's real steps (Phase 3): finished ones with a check, the running one with
// Flow's pulse, retries as their own lines. Reused by Flow now and the Connect mySAU modal later.
// The list is an ARIA live region, so screen readers hear each step as it starts.
import type { LiveState } from '../hooks/useLiveProgress'
import { Icon } from './Icon'

/** Flow's three-dot pulse (still under reduced motion). */
export function FlowPulse({ label = 'Flow is working' }: { label?: string }) {
  return <span className="flow-pulse" role="img" aria-label={label}><i /><i /><i /></span>
}

export function LiveProgress({ state, slowNote = 'Still working, this one’s a big plan…', hideDone = false }: { state: LiveState<unknown>; slowNote?: string; hideDone?: boolean }) {
  const steps = hideDone ? state.steps.filter(step => step.status === 'active') : state.steps
  return <div className="live-progress" role="status" aria-live="polite">
    <ul>
      {steps.map(step => <li key={step.id} className={`live-step ${step.status}`}>
        {step.status === 'active' ? <FlowPulse label="In progress" /> : step.status === 'done' ? <span className="live-step-icon done" aria-label="Done"><Icon name="check" size={12} /></span> : <span className="live-step-icon failed" aria-label="Didn’t work">!</span>}
        <span>{step.label}</span>
      </li>)}
      {state.retries.map(retry => <li key={`retry-${retry.n}`} className="live-step retry"><span className="live-step-icon retry" aria-hidden="true">↻</span><span>{retry.label}</span></li>)}
    </ul>
    {state.slow && slowNote && state.status === 'running' && <p className="live-slow-note">{slowNote}</p>}
  </div>
}
