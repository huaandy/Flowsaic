// The Semester Planner's data and the numbers other pages take from it (Nov 30).
//
// Every student starts with an empty planner. Courses are real SAU courses found with the existing
// read-only /search and /courses/{id} lookups; the plan itself is saved on this device only (per
// student, in localStorage), because there is no planner table or endpoint yet (semester 2).

export type PlannerCourse = { code: string; title: string; credits: number }
/** Term name ("Fall 2027") -> its courses. Kept in term order. */
export type PlannerTerms = Record<string, PlannerCourse[]>

export const plannerKey = (studentId: string) => `flowsaic-planner:${studentId}`

const SEASONS = ['Spring', 'Summer', 'Fall'] as const

function parseTerm(name: string): { season: number; year: number } | null {
  const match = /^(Spring|Summer|Fall) (\d{4})$/.exec(name.trim())
  return match ? { season: SEASONS.indexOf(match[1] as typeof SEASONS[number]), year: Number(match[2]) } : null
}

const termIndex = (name: string) => { const parsed = parseTerm(name); return parsed ? parsed.year * 3 + parsed.season : Number.MAX_SAFE_INTEGER }

export const termOrder = (a: string, b: string) => termIndex(a) - termIndex(b)

/** The term after `name`: Spring -> Summer -> Fall -> next Spring. */
export function nextTerm(name: string): string {
  const parsed = parseTerm(name)
  if (!parsed) return name
  return parsed.season === 2 ? `Spring ${parsed.year + 1}` : `${SEASONS[parsed.season + 1]} ${parsed.year}`
}

/** The registration term if it reads like "Spring 2027", otherwise the next term from today. */
export function firstPlannableTerm(registrationTerm: string, today = new Date()): string {
  if (parseTerm(registrationTerm)) return registrationTerm
  const month = today.getMonth()
  return month < 4 ? `Summer ${today.getFullYear()}` : month < 7 ? `Fall ${today.getFullYear()}` : `Spring ${today.getFullYear() + 1}`
}

/** The semester "Add semester" creates: the first plannable term, or the one after the last planned. */
export function termToAdd(terms: PlannerTerms, registrationTerm: string): string {
  const names = Object.keys(terms).sort(termOrder)
  let next = names.length ? nextTerm(names[names.length - 1]) : firstPlannableTerm(registrationTerm)
  while (terms[next]) next = nextTerm(next)
  return next
}

export const sortTerms = (terms: PlannerTerms): PlannerTerms =>
  Object.fromEntries(Object.entries(terms).sort(([a], [b]) => termOrder(a, b)))

export const termCredits = (courses: PlannerCourse[]) => courses.reduce((total, course) => total + course.credits, 0)

export function plannerSummary(terms: PlannerTerms) {
  const courses = Object.values(terms).flat()
  return {
    credits: termCredits(courses),
    codes: new Set(courses.map(course => course.code)),
    /** Where each code is planned, for "already planned in Fall 2027". */
    termOf: new Map(Object.entries(terms).flatMap(([term, list]) => list.map(course => [course.code, term] as const))),
  }
}

/**
 * The semester the plan reaches `creditsNeeded`, adding planned credits term by term.
 * null when the plan doesn't cover them yet.
 */
export function finishTerm(terms: PlannerTerms, creditsNeeded: number): string | null {
  let total = 0
  for (const [term, courses] of Object.entries(sortTerms(terms))) {
    total += termCredits(courses)
    if (total >= creditsNeeded && courses.length) return term
  }
  return null
}

/** The Create Schedule draft as planner courses (one per course code). */
export const draftAsCourses = (sections: { code: string; title: string | null; credits: number }[]): PlannerCourse[] =>
  sections.filter((section, index, all) => all.findIndex(other => other.code === section.code) === index)
    .map(section => ({ code: section.code, title: section.title ?? section.code, credits: section.credits }))

/**
 * The plan as every page shows it: the saved planner with the Create Schedule draft folded into the
 * registration term (that semester appears as soon as the draft has a course). Draft courses come
 * first and win over a planner copy of the same code in that term. Nothing here is saved: the
 * draft stays the source of truth for the registration term.
 */
export function withDraft(terms: PlannerTerms, registrationTerm: string, draft: PlannerCourse[]): PlannerTerms {
  if (!draft.length) return terms
  const codes = new Set(draft.map(course => course.code))
  const own = (terms[registrationTerm] ?? []).filter(course => !codes.has(course.code))
  return sortTerms({ ...terms, [registrationTerm]: [...draft, ...own] })
}

/** Read a saved plan, dropping anything malformed (an older format, a hand edit). */
export function readPlanner(raw: unknown): PlannerTerms {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const out: PlannerTerms = {}
  for (const [term, list] of Object.entries(raw as Record<string, unknown>)) {
    if (!parseTerm(term) || !Array.isArray(list)) continue
    out[term] = list.filter((item): item is PlannerCourse =>
      !!item && typeof item === 'object' && typeof (item as PlannerCourse).code === 'string' &&
      typeof (item as PlannerCourse).title === 'string' && typeof (item as PlannerCourse).credits === 'number')
  }
  return sortTerms(out)
}
