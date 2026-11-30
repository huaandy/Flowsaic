// Semester Planner (Nov 30): every student starts with an empty plan. The registration term also
// shows the Create Schedule draft (what "Add to plan" in the catalog fills), always in sync; removing
// or moving a draft course changes the draft itself, and a course added or moved into the
// registration term goes into the draft (it stays a planner-only course when it has no open section). Semesters are added and removed
// here; courses are real SAU courses found with the read-only /search and /courses/{id} lookups. The
// plan is saved on this device only, per student (src/planner.ts), and it feeds the planned credits
// on Degree Progress and the Dashboard. Nothing here writes to the backend.
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { ApiBlockedCourse, ApiProgress, ApiSearchResult } from '../api/types'
import { Icon } from '../components/Icon'
import { finishTerm, plannerSummary, sortTerms, termCredits, termToAdd, withDraft, type PlannerCourse, type PlannerTerms } from '../planner'
import type { SchedulingPreferences } from '../types'

type Props = {
  terms: PlannerTerms
  setTerms: (terms: PlannerTerms) => void
  draftCourses: PlannerCourse[]
  addToDraft: (code: string) => Promise<boolean>
  removeFromDraft: (code: string) => void
  clearFromDraft: (codes: string[]) => void
  registrationTerm: string
  termId: string
  hours: ApiProgress['hours'] | null
  blocked: ApiBlockedCourse[]
  preferences: SchedulingPreferences
  openCatalog: (code: string) => void
  scheduleTerm: (courses: PlannerCourse[], term: string) => void
  askFlow: (question: string) => void
  onToast: (message: string) => void
  onError: (error: unknown) => void
}

export function Planner({ terms, setTerms, draftCourses, addToDraft, removeFromDraft, clearFromDraft, registrationTerm, termId, hours, blocked, preferences, openCatalog, scheduleTerm, askFlow, onToast, onError }: Props) {
  const [addingTo, setAddingTo] = useState('')
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<ApiSearchResult[]>([])
  const [searching, setSearching] = useState(false)
  const [confirmRemove, setConfirmRemove] = useState('')
  const shown = withDraft(terms, registrationTerm, draftCourses)
  const draftCodes = new Set(draftCourses.map(course => course.code))
  const isDraft = (code: string, term: string) => term === registrationTerm && draftCodes.has(code)
  const termNames = Object.keys(shown)
  const summary = plannerSummary(shown)

  useEffect(() => {
    const q = query.trim()
    if (!addingTo || q.length < 2) { setResults([]); return }
    let cancelled = false
    setSearching(true)
    const timer = window.setTimeout(() => {
      api.search(q, 8)
        .then(found => { if (!cancelled) setResults(found.results) })
        .catch(error => { if (!cancelled) { setResults([]); onError(error) } })
        .finally(() => { if (!cancelled) setSearching(false) })
    }, 300)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [query, addingTo])

  const save = (next: PlannerTerms) => setTerms(sortTerms(next))
  const addSemester = () => { const name = termToAdd(shown, registrationTerm); save({ ...terms, [name]: [] }); onToast(`${name} added to your planner`) }
  const removeSemester = (term: string) => {
    const removed = shown[term] ?? []
    const { [term]: _gone, ...rest } = terms
    const fromDraft = removed.filter(course => isDraft(course.code, term)).map(course => course.code)
    if (fromDraft.length) clearFromDraft(fromDraft)
    save(rest); setConfirmRemove('')
    onToast(removed.length ? `${term} and its ${removed.length} ${removed.length === 1 ? 'course' : 'courses'} removed` : `${term} removed`)
  }
  const askRemove = (term: string) => shown[term]?.length ? setConfirmRemove(term) : removeSemester(term)
  const closeSearch = () => { setAddingTo(''); setQuery(''); setResults([]) }
  const addCourse = async (term: string, result: ApiSearchResult) => {
    const already = summary.termOf.get(result.code)
    if (already) { onToast(`${result.code} is already planned in ${already}`); return }
    closeSearch()
    if (term === registrationTerm && await addToDraft(result.code)) return // the draft shows here
    let credits = 3
    try { credits = (await api.course(result.course_id, termId || undefined)).credits ?? 3 } catch { /* keep the usual 3 */ }
    save({ ...terms, [term]: [...(terms[term] ?? []), { code: result.code, title: result.title, credits }] })
    onToast(term === registrationTerm ? `${result.code} has no open section in ${term}, so it's planned here but not in your Create Schedule draft` : `${result.code} added to ${term}`)
  }
  const moveCourse = async (code: string, from: string, to: string) => {
    if (from === to || !shown[to]) return
    const course = shown[from]?.find(item => item.code === code)
    if (!course) return
    if (isDraft(code, from)) clearFromDraft([code]) // it leaves the draft and becomes a planned course
    const rest = { ...terms, [from]: (terms[from] ?? []).filter(item => item.code !== code) }
    if (to === registrationTerm) {
      // Into the registration term = back into the Create Schedule draft, like "Add to plan".
      save(rest)
      if (await addToDraft(code)) return
      save({ ...rest, [to]: [...(rest[to] ?? []).filter(item => item.code !== code), course] })
      onToast(`${code} has no open section in ${to}, so it's planned here but not in your Create Schedule draft`)
      return
    }
    save({ ...rest, [to]: [...(rest[to] ?? []).filter(item => item.code !== code), course] })
    onToast(`${code} moved to ${to}`)
  }
  const removeCourse = (code: string, term: string) => {
    if (isDraft(code, term)) removeFromDraft(code)
    if (terms[term]?.some(item => item.code === code)) save({ ...terms, [term]: terms[term].filter(item => item.code !== code) })
  }

  // A prereq group is met by courses already taken or in progress (the backend's blocked list
  // leaves those out), or by a course planned in an earlier semester. "A + B" needs both.
  const blockedByCode = new Map(blocked.map(course => [course.code, course]))
  const prereqWarning = (code: string, termIndex: number) => {
    const course = blockedByCode.get(code)
    if (!course) return ''
    const earlier = new Set(termNames.slice(0, termIndex).flatMap(name => shown[name].map(item => item.code)))
    const open = course.missing_prereqs.find(group => !group.some(option => option.split('+').every(part => earlier.has(part.trim()))))
    return open ? `Needs ${open.join(' or ')} first` : ''
  }

  const leftAfterNow = hours?.required ? Math.max(0, hours.required - hours.earned - hours.in_progress) : null
  const finish = leftAfterNow === null ? null : leftAfterNow === 0 ? 'now' : finishTerm(terms, leftAfterNow)
  const projection = leftAfterNow === null ? 'Connect mySAU or pick a degree plan to project graduation'
    : finish === 'now' ? 'Your current enrollment covers your remaining credits'
    : finish ? `Projected to finish after ${finish}`
    : `${leftAfterNow - summary.credits} credits still to plan`

  return <>
    <div className="planner-toolbar card"><div><strong>Academic roadmap</strong><span>{summary.credits} planned credits · Target {preferences.minCredits}–{preferences.maxCredits} per term · {projection}</span></div><div><button className="ghost" onClick={() => askFlow('Review my semester roadmap for prerequisites, workload, and graduation timing.')}><Icon name="chat" size={15} /> Ask Flow</button><button className="ghost" onClick={addSemester}><Icon name="plus" size={15} /> Add semester</button></div></div>
    {termNames.length === 0 && <div className="card planner-empty"><span className="feature-icon purple"><Icon name="layers" /></span><strong>No semesters planned yet</strong><p>Add a semester, then add the courses you plan to take. Your plan is saved on this device as you go, and its credits count toward the projections on Degree Progress and the Dashboard.</p><button className="primary" onClick={addSemester}><Icon name="plus" size={15} /> Add {termToAdd(terms, registrationTerm)}</button></div>}
    <div className="term-grid planner-term-grid">{termNames.map((term, termIndex) => {
      const courses = shown[term]
      const credits = termCredits(courses)
      const warnings = courses.map(course => prereqWarning(course.code, termIndex)).filter(Boolean)
      return <article className="term card planner-term planned" key={term} onDragOver={event => event.preventDefault()} onDrop={event => { const [code, from] = event.dataTransfer.getData('text/plain').split('|'); if (code && from) moveCourse(code, from, term) }}>
        <div className="planner-term-head"><div><span className="term-status planned">{term === registrationTerm ? 'Registration term' : 'Planned'}</span><h2>{term}</h2></div><div className="planner-term-head-actions"><span className={`credit-total ${credits > preferences.maxCredits ? 'overload' : ''}`}>{credits} credits</span><button className="term-remove" aria-label={`Remove ${term}`} title={`Remove ${term}`} onClick={() => askRemove(term)}>×</button></div></div>
        {credits > preferences.maxCredits && <div className="term-warning"><Icon name="calendar" size={14} />Above your {preferences.maxCredits}-credit preference</div>}
        {!term.startsWith('Summer') && credits > 0 && credits < preferences.minCredits && <div className="term-warning"><Icon name="calendar" size={14} />Below your {preferences.minCredits}-credit preference</div>}
        {warnings.length > 0 && <div className="term-warning"><Icon name="book" size={14} /><span>{warnings[0]}</span></div>}
        <div className="planner-course-list">{courses.length === 0 && <p className="planner-term-empty">No courses yet.</p>}{courses.map(course => {
          const warning = prereqWarning(course.code, termIndex)
          return <div className={`course-chip planner-course-chip ${warning ? 'has-warning' : ''}`} draggable onDragStart={event => event.dataTransfer.setData('text/plain', `${course.code}|${term}`)} key={course.code}><i className="blue" /><button className="planner-course-main" onClick={() => openCatalog(course.code)}><strong>{course.code} · {course.credits} cr</strong><small>{course.title}</small>{isDraft(course.code, term) && <em className="planner-draft-tag" title="It's in your Create Schedule draft for this term">In Create Schedule draft</em>}</button><span className="planner-course-actions"><button aria-label={isDraft(course.code, term) ? `Remove ${course.code} from your draft` : `Remove ${course.code}`} title={isDraft(course.code, term) ? 'Removes it from your Create Schedule draft' : undefined} onClick={() => removeCourse(course.code, term)}>×</button><span className="drag">••</span></span>{termNames.length > 1 && <span className="planner-course-actions planner-move-row"><select aria-label={`Move ${course.code}`} value={term} onChange={event => moveCourse(course.code, term, event.target.value)}>{termNames.map(name => <option key={name} value={name}>{name === term ? `In ${name}` : `Move to ${name}`}</option>)}</select></span>}</div>
        })}</div>
        {addingTo === term
          ? <div className="planner-add-search"><div className="planner-add-input"><Icon name="search" size={15} /><input autoFocus value={query} placeholder="Course code or title, e.g. CSCI 3103" onChange={event => setQuery(event.target.value)} onKeyDown={event => { if (event.key === 'Escape') closeSearch() }} /><button className="ghost" onClick={closeSearch}>Cancel</button></div>
              {query.trim().length >= 2 && <div className="planner-add-results">{searching && !results.length ? <p>Searching…</p> : results.length ? results.map(result => <button key={result.course_id} onClick={() => addCourse(term, result)}><strong>{result.code}</strong><span>{result.title}</span>{summary.termOf.has(result.code) ? <small>In {summary.termOf.get(result.code)}</small> : !result.offered && <small>Not offered this term</small>}</button>) : <p>No matching courses.</p>}</div>}</div>
          : <button className="add-course" onClick={() => { setAddingTo(term); setQuery(''); setResults([]) }}><Icon name="plus" /> Add course</button>}
        {courses.length > 0 && <button className="term-schedule-button" onClick={() => scheduleTerm(courses, term)}>Send to Create Schedule <Icon name="arrow" size={14} /></button>}
      </article>
    })}</div>
    {confirmRemove && <div className="modal-backdrop" onMouseDown={() => setConfirmRemove('')}><section className="event-dialog sign-out-dialog" onMouseDown={event => event.stopPropagation()}><span className="feature-icon pink"><Icon name="calendar" /></span><h2>Remove {confirmRemove}?</h2><p>{(() => { const list = shown[confirmRemove] ?? []; const inDraft = list.filter(course => isDraft(course.code, confirmRemove)).length; return `Its ${list.length} planned ${list.length === 1 ? 'course' : 'courses'} will be removed from your planner too${inDraft ? `, including ${inDraft} from your Create Schedule draft` : ''}.` })()}</p><div className="event-dialog-actions"><button className="ghost" onClick={() => setConfirmRemove('')}>Cancel</button><button className="sign-out-confirm" onClick={() => removeSemester(confirmRemove)}>Remove semester</button></div></section></div>}
  </>
}
