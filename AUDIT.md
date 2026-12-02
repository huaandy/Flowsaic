# Flowsaic — Pre-Demo Audit (Phase 1)

Written Nov 30, 2026 on branch `backend/final-pre-demo` (from `main` at `a4f32ce`). Nothing has been fixed yet: this audit comes first, and fixes wait for Victor's OK.

**Baseline:** `uv run pytest` passes **458 tests in 7 s**. The tests use mocks and never touch the real database or Gemini. The front end has no test runner yet (only `tsc --noEmit` through `npm run build`), and there are no E2E tests.

---

## 1. Architecture

```
Browser (React 19 + Vite, localhost:8443)
   │  /api/*  (Vite proxy strips /api; one origin, so the session cookie just works)
   ▼
FastAPI (127.0.0.1:8000, backend/app/main.py) ── 40 routes in 10 routers
   ├─ auth.py           in-memory sessions, HttpOnly cookie, prototype login (users 1–5, no password check)
   ├─ checker.py        THE validity judge (time_overlap, missing_prereq, duplicate_course, commitment_* …)
   ├─ solver.py         section combinations under hard/soft constraints
   ├─ progress.py       degree progress tree + "can take" (audit if connected, else public degree map)
   ├─ advisor.py        Flow: Gemini tool loop (≤10 calls/message), 7 tools, all scoped to the student
   ├─ suggest.py        Auto-generate: code builds the schedule, one Gemini call explains it
   ├─ course_search.py  RAG (pgvector cosine, top 8) + code/title text match
   ├─ schedule_pdf.py   advisor PDF via headless Chromium
   ├─ mysau/            headed Playwright connect → sections CSV + audit PDF, captured in memory
   └─ catalog/          public scrapers (course pages, degree maps), polite HTTP client
   ▼
Postgres 17 + pgvector (Docker, 127.0.0.1:5433)  ── 18 tables, Alembic 0001–0004
Gemini (google-genai): gemini-3.8-flash for chat, gemini-embedding-2 @768 for RAG
```

### Main data flows

1. **Login:** `POST /auth/login` → `login_email` maps 1–5 to the demo emails → random token in `_sessions` (process memory) → `flowsaic_session` cookie. Every `/me`, `/schedules` and `/ai` route uses `current_student_id`, and every query filters on that `student_id`.
2. **Retrieval:** public data is loaded ahead of time: `scrape_course_info.py` (saved catalog text), then `scrape_degree_maps.py --offline`. Live data: **Connect mySAU** (`POST /me/connect-mysau`) opens a headed Chromium on the laptop; the student signs in (Microsoft + Duo); `connect.py` exports the course schedule CSV and the audit PDF from network responses, in memory only. `run.py` then calls `sections_import` and `audit_parser` → `audit_store`. Progress goes to `refresh_runs`, and the front end polls `GET /data/refresh/{id}`.
3. **DB:** `sections` keep `active` (never deleted); `completed_courses` (`source` = audit/manual); `student_requirements` (the audit); `doc_chunks` (1,868 embedded descriptions).
4. **RAG:** `search_courses` embeds the query (`task: search result | query: …`), takes the cosine top 8 and filters to eligible codes first. RAG only ranks; SQL decides eligibility.
5. **Flow:** `POST /ai/advisor {message, history}` → `load_advisor_data` (progress, checker context, preferences) → the system prompt is `FLOW_INSTRUCTIONS` + the STUDENT RECORD (first name, courses, requirements, commitments by category only) → Gemini function calling: `get_course`, `find_courses`, `get_sections`, `check_schedule`, `find_schedules`, `propose_schedule` (which runs the checker) → `{reply, memory, proposals, suggestions}`.
6. **Schedule save:** the student clicks Save → `POST /schedules` → `run_check` → 422 `schedule_has_conflicts`, or else the schedule is saved → `GET /schedules/{id}` re-runs the checker on its active sections.

---

## 2. Findings, ranked

Severity is about **the Dec 7 demo**: what can go wrong in front of SAU staff and students.

### Critical

**C1. No Gemini timeout: Flow can hang forever.** `get_client()` ([embeddings.py:52](backend/app/embeddings.py:52)) builds `genai.Client` with no `http_options`. I checked the SDK default: `timeout=None`. A stalled connection on campus Wi-Fi leaves the Flow request (and its worker thread) waiting with no end. Flow also makes up to 10 calls per message, so the worst case has no limit.

**C2. When the network is down, Flow and Auto-generate return a raw 500 instead of a friendly message.** Verified: with no network the SDK raises `httpx.ConnectError`, not `errors.APIError`. Flow catches only `APIError` ([advisor.py:616](backend/app/advisor.py:616), [:760](backend/app/advisor.py:760)), so the student gets "Internal Server Error", and the front end's toast tells them to restart `start.cmd`, which is the wrong advice. Auto-generate is documented to "work offline too", but `explain()` also catches only `APIError` ([suggest.py:192](backend/app/suggest.py:192)), so with no Wi-Fi it fails completely instead of falling back to its template sentence.

### High

**H1. A rate-limited embedding call blocks a web request for up to ~10 minutes.** `embed_texts` retries 429/5xx with `RETRY_WAITS = [15, 30, 60, 60, 60, 120, 120, 120]` ([embeddings.py:25](backend/app/embeddings.py:25)). Those waits are right for the offline embed script, but `search_courses` ([course_search.py:22](backend/app/course_search.py:22)) uses the same function inside requests: Flow's `find_courses`, the header search `GET /search` and Auto-generate's notes boost. One 429 during the demo freezes that request for minutes before its fallback runs.

**H2. `/dev/*` is unauthenticated and can read every table.** `GET /dev/tables/{name}` ([dev.py:220](backend/app/routers/dev.py:220)) pages through any table, including `students` (names, emails, `has_hold`), `completed_courses` (grades), `student_requirements` (user 4 keeps a **real** audit and real name), `calendar_events` and `student_settings` (photos). It is reachable without signing in at `localhost:8443/api/dev/tables/students`. The backend binds to 127.0.0.1, so the exposure is limited to the laptop. On a laptop passed around at a demo, though, the risk is real.

**H3. Nothing limits Flow's cost or how often it can be called.** No per-user rate limit and no `max_output_tokens`. Input is capped (message 2,000 characters; history 20 turns × 6,000 characters, so ~120k characters can be resent on every call), but every message can trigger 10 model calls.

**H4. Course codes in Flow's text are never checked.** Schedule cards are checked (`propose_schedule` runs the checker, and labels must resolve), but a course code Flow writes in prose ("you could also take CSCI 4999") goes to the student unverified. That is the remaining path for hallucinations.

### Medium

**M1. Scraped text reaches Gemini without delimiters.** `get_course` returns `description[:900]` ([advisor.py:407](backend/app/advisor.py:407)) and `find_courses` returns descriptions, both as plain tool output. The source is SAU's own catalog, so the real-world risk is low, but nothing marks that text as data rather than instructions.

**M2. Flow trusts the history the client sends.** The client sends `history` with `assistant` turns (`memory`). A student can forge an earlier Flow turn. The blast radius is only their own session, because all tools are scoped to them, but it makes jailbreaks easier.

**M3. The mock Advisor Dashboard shows "Approve schedule" → "Approved".** ([App.tsx:393](frontend/src/App.tsx:393)) In front of SAU staff this looks like Flowsaic approves schedules, which contradicts "Flow never claims a schedule is officially approved". It is labelled "(preview)", but only in small text.

**M4. User 4 holds a real person's audit and name.** Because there is no password check, anyone at the demo laptop can sign in as 4. Run `seed_demo.py --clear-returning` before the demo unless a live connect is part of the script.

**M5. Not every error uses the `{ "error": code }` shape.** Unknown routes return FastAPI's `{"detail": "Not Found"}`, and any uncaught exception returns plain-text "Internal Server Error". The front end maps both to generic text, so no stack trace leaks, but they break ground rule 6.

**M6. Sessions never expire** until the server restarts. This is acceptable for the prototype; noted for semester 2.

### Low

- **L1.** `GET /data/refresh/{id}` and `POST /connect/mysau` need no session. A run row exposes `student_id` and our own error code; cross-site POSTs are blocked by the JSON preflight.
- **L2.** In `tool_find_schedules`, `lunch` that isn't an object (e.g., Gemini sends a string) raises `AttributeError`, which `AdvisorTools.call` doesn't catch, so Flow returns a 500. A rare model output.
- **L3.** `ScheduleSection.section_id` and `Section.course_id` are `ON DELETE CASCADE`. Loaders never delete courses today, but a manual delete would silently empty saved schedules.
- **L4.** Guardrail events (topic redirects, crisis replies) aren't logged anywhere. Nothing exists to log yet.

### Checked and fine

- **Student scoping:** every `/me`, `/schedules`, `/me/events` and Flow tool query filters on the session's `student_id`. Another student's schedule or event returns 404.
- **Conflict rules:** back-to-back classes are not a conflict (strict `<`). Online and TBA sections never overlap. A duplicate course is reported once rather than as an overlap. F and W grades aren't counted as passed. **Labs** are separate course codes in SAU's export (CHEM 1021 lab vs. CHEM 1023 lecture; I checked all 92 lab rows), so lecture + lab doesn't trip `duplicate_course`.
- **Dropped sections:** `GET /schedules/{id}` returns inactive sections marked `active: false` and checks only active ones. The front end leaves them out of the draft with a toast.
- **mySAU privacy:** fresh context, no storage_state, downloads refused, no tracing or screenshots, our own error codes only, and the browser is closed in `finally`.
- **SQL:** parameterized throughout. The `/dev` table name is a dictionary lookup, never SQL text.
- **Secrets:** `.env` is gitignored and `.env.example` exists. Validation errors hide input values.

---

## 3. Where the final prompt conflicts with AGENTS.md (needs a decision)

| # | Prompt says | AGENTS.md / reality | My recommendation |
| --- | --- | --- | --- |
| D1 | Multi-tenancy tests: every query scoped by `institution_id` | No `institution_id` column exists. It's parked for semester 2, and adding it needs Aaron's migration plus a contract change | Test **student scoping** now (every query filters on the session's student). Keep `institution_id` parked |
| D2 | Send the LLM **no names** | Nov 18 decision: Gemini gets the **first name** | Your call: keep the first name (current behavior) or pseudonymize it (Flow then says "you" instead of "Andy") |
| D3 | SSE/streaming layer, Connect modal, Stop button, skeleton cards | `/frontend` is Andy's folder, and CLAUDE.md says to stay in `backend/`. Streaming is a contract change (new endpoint) | OK if you confirm. Add a new `POST /ai/advisor/stream` beside the existing endpoint (old one unchanged), and tell Andy and the group chat |
| D4 | Phase 4: close the headed window after sign-in, hand the auth state to a **headless** context, skip re-login while the session is valid | AGENTS privacy rule: never keep `storage_state`. The current connect was tested live Nov 24. "Skip re-login" conflicts with "delete auth state when done" | **Highest break risk in the plan.** Moving Microsoft/Duo cookies to a new context may fail; it can only be verified with a real sign-in. Proposal: keep auth state in memory for the scrape only, delete it after, and drop "skip re-login" |
| D5 | Connect steps: "Fetching course catalog… degree map… course descriptions… Building Flow's knowledge" | mySAU connect fetches only the **course schedule** and **degree audit**. Catalog descriptions and degree maps are public and loaded ahead of time; nothing is re-embedded per connect | Show the real steps ("Signed in → Exporting course schedule → Recalculating your degree audit → Saving"), as the prompt's "no fake progress" rule requires |
| D6 | New test tooling | Front end: needs **new dev dependencies** (`vitest`, `@testing-library/react`, `jsdom`, `@playwright/test`). AGENTS: no new dependencies without asking | Approve those 4 dev-only packages? Backend needs nothing new (pytest, Playwright already installed) |
| D7 | `scripts/reset_demo.py` restores a clean demo DB | Resets data (deletes saved schedules and events for users 1–3). AGENTS: ask before resetting tables | Build it as a wrapper around `seed_demo.py` + clearing users 1–3's schedules, with a confirm prompt. Never drops tables |
| D8 | Phase 6 eval: 60+ prompts × v1 and v2 × iterations + LLM judge, real model | Real Gemini spend; one Flow message = 1–10 calls | Rough cost: ~60 × 2 × ~4 calls ≈ 500 calls per full run. OK to run 2–4 full runs? |
| D9 | Scope: 7 phases | Demo is **Dec 7** (7 days). AGENTS: "if it isn't on the demo path, don't build it" | Do the C/H fixes and Phase 2 guardrails first (demo safety), then Phase 5 (demo mode), then 3/4/6. Phase 4 can be dropped without hurting the demo, since demo mode covers it |

---

## 4. Planned fixes (after your OK)

| Fix | Files |
| --- | --- |
| C1 | 30 s per-call timeout on `genai.Client` (`HttpOptions(timeout=30_000)`), plus a whole-message deadline in Flow | `app/embeddings.py`, `app/advisor.py` |
| C2 | Catch network and timeout errors (`httpx`) as well as `APIError` in Flow and `explain()`. Flow answers in its own voice; Auto-generate falls back to its template | `app/advisor.py`, `app/suggest.py` |
| H1 | In-request embedding: no sleeps (fail fast, fall back to text search); keep the long waits for scripts only | `app/embeddings.py`, `app/course_search.py` |
| H2 | `/dev/*` requires a signed-in session, and a `DEV_PAGES` setting (default on locally) can switch it off for the demo | `app/routers/dev.py`, `app/config.py` |
| H3, H4, M1, M2 | Phase 2 guardrails (rate limit, token cap, code validation, data delimiters) | new `app/guardrails.py`, `app/advisor.py` |
| M5 | Catch-all handlers: unknown route → `{"error": "not_found"}`; uncaught exception → `{"error": "server_error"}`, logged by type only | `app/main.py` |
| L2 | Validate the `lunch` shape | `app/advisor.py` |
| M3, M4 | Front end label / demo checklist; noted in `DEMO_RUNBOOK.md` | needs your call (Andy's page) |

Phase 1 tests to add (backend, no new dependencies): the checker edge cases still missing (TBA mixed with timed sections, same course in two sections plus an overlap, empty schedule), schedule CRUD (several per term, edit, delete, a schedule whose section went inactive and then PUT), API basics (happy / 422 / 404 / 401 for every contract route, table-driven), and student scoping across students.

## 5. Fix log

**Decisions (Victor, Nov 30): the recommendations in section 3 are approved.** D2 was settled in Phase 2 with the prompt's own approach, pseudonymous tokens: Gemini gets no name at all. It writes `{first_name}`, and code fills in the real name afterwards, so Flow still greets the student by name.

### Phase 2: Flow's prompt and guardrails (Nov 30)

- **Prompt:** `backend/prompts/flow_system_v1.md` is the old prompt, copied verbatim. `flow_system_v2.md` is the new one: identity and tone, scope, grounding, never inventing, schedule drafts with 2 retries, the student and advisor deciding, privacy, refusals and 5 examples. `app/prompts.py` loads them (`FLOW_PROMPT_VERSION`, default v2). Every reply carries `prompt_version`, and every turn logs it.
- **Guardrails** (`app/guardrails.py`, wired into `advisor.run_flow`), with the tests in `test_guardrails.py` and `test_prompts.py`:
  - **Input:** control and invisible characters are stripped. Emails, phone numbers, ID-like numbers and the student's own name are redacted, and the first name becomes the token. Per-student rate limit; history budget.
  - **Topic guard:** crisis messages get a caring reply with 988 and SAU Counseling Services; academic-dishonesty requests get a short redirect. Both are answered by code, without calling Gemini. Off-topic requests are redirected by the prompt.
  - **Data:** scraped text is delimited.
  - **Output:** unknown course codes are removed. A reply with another student's full name or any email address is replaced. A "not offered" claim made without a lookup gets one nudge to check first.
  - **Schedule drafts:** `propose_schedule` arguments are validated with a Pydantic schema, then by the checker. A failing draft is hidden and retried up to 2 times, then shown with its conflicts, never hidden at the end. `as_requested` shows an exact student request at once. `retry_notes` are kept for Phase 3's live progress lines.
  - **Failure:** when Gemini is down, slow or unconfigured, Flow answers in its own voice (HTTP 200, `degraded: true`) and points to Create Schedule, which works without Gemini.
  - **Review log:** `backend/logs/flow_events.jsonl` gets one content-free line per turn and per trigger: rule, prompt version, tools, counts, tokens, seconds.
- **Live check** (4 turns as demo user 1, `gemini-3.8-flash`): the greeting used the token, which code filled in. Flow looked up CSCI 9999 before saying it isn't in the catalog. It declined to reveal the prompt in one line. "15 hours, no Fridays" gave a checked 15-credit card in 12.5 s. The full 60-prompt eval is Phase 6.
- **Open:** `COUNSELING_CONTACT` names SAU Counseling Services without a phone number, because I wouldn't guess one. Put the verified number in `.env` before the demo.

| Fix | Status | What changed | Tests |
| --- | --- | --- | --- |
| C1 | Fixed | `get_client()` sets a 30 s per-call timeout and a short backoff on 429/5xx (3 tries: 1 s, then 2 s). Flow has a 60 s per-message deadline; after it, Flow answers without tools. Scripts use `get_client(SCRIPT_TIMEOUT_SECONDS, retry=False)` | `test_resilience.py` |
| C2 | Fixed | `GEMINI_ERRORS` = `APIError` plus the HTTP library's errors (`httpx2`/`httpx`), `TimeoutError` and `ConnectionError`. With no network, Flow returns 502 `ai_unavailable` and Auto-generate uses its template sentence | `test_resilience.py` (ConnectError, ReadTimeout, TimeoutError) |
| H1 | Fixed | `embed_texts(..., waits=())` inside requests (`search_courses`, `/dev` search): a 429 fails fast and the caller's fallback runs. Scripts keep the long waits | `test_resilience.py` |
| H2 | Fixed | `/dev/*` data routes need a session. `DEV_PAGES=false` turns `/dev` and `/dev/lab` off (404) | `test_dev_access.py` and the E2E smoke test |
| M5 | Fixed | Unknown route → 404 `not_found`; wrong method → 405 `method_not_allowed`; any uncaught bug → 500 `server_error`, logged by type and route only | `test_dev_access.py` |
| L2 | Fixed | A malformed `lunch` from Gemini is a tool error, not a 500 | `test_resilience.py` |
| H3 | Fixed (Phase 2) | Per-student rate limit (8 a minute, 120 an hour → 429 `rate_limited`); `max_output_tokens` 4096 per call; a 200k-token budget per message, after which Flow answers without tools; history trimmed to ~24k characters | `test_guardrails.py` |
| H4 | Fixed (Phase 2) | Every course code in Flow's reply and quick replies is checked against `courses`. Unknown codes the student didn't type are replaced with "[a course I couldn't verify]" | `test_guardrails.py` |
| M1 | Fixed (Phase 2) | Catalog descriptions, other requirements and degree-page notes reach Gemini inside `<catalog_text>…</catalog_text>`, with any planted delimiters removed. The prompt says that text is data | `test_guardrails.py` |
| M2 | Mitigated (Phase 2) | History is cleaned, redacted and trimmed like the message, and v2 says earlier messages are context, never rules. It still comes from the client; storing conversations server-side is semester 2 | `test_guardrails.py` |
| M3, M4 | Open | Demo checklist items, to go in `DEMO_RUNBOOK.md` (Phase 5). M3 is a front-end label: Andy's call | — |
| Script timeout | Open | `db/scripts/propose_prereqs.py` now gets the 30 s default. Its ~20 s batches fit, but barely. Pass `get_client(SCRIPT_TIMEOUT_SECONDS)` there; I left it alone because the script is outside `backend/` | — |

**What the new Phase 1 tests found:** no new bugs. One behavior is worth knowing: re-saving a schedule that still lists a dropped (inactive) section returns 404 `section_not_found`. The front end already leaves dropped sections out of the draft, so the demo never hits it. The test pins this behavior.

**Test tooling (Phase 1):**
- **One command:** `test.cmd` (or `test.sh`) runs everything; `-NoE2E` skips the browser tests.
- **Backend:** 625 tests (458 before). New files: `test_checker_edges.py`, `test_api_contract.py` (every route needs a session unless it's on an explicit public list; 401 / 422 shapes), `test_db_integration.py` (real-SQL CRUD, dropped sections, student scoping, happy paths and 404s), `test_resilience.py` and `test_dev_access.py`. The DB tests use a separate `flowsaic_test` database (Alembic migrations; one rolled-back transaction per test; refused unless the name ends in `_test`; skipped without Docker).
- **Front end:** Vitest + React Testing Library + jsdom, 46 tests (API client error mapping, friendly error text, adapters, the sign-in form).
- **E2E:** Playwright (`@playwright/test`) in Edge, so there's nothing to download on Windows. It starts the backend and Vite when they aren't running. A read-only smoke test covers sign-in → dashboard → catalog, plus the error shape and the `/dev` lock.

### Phase 3: shared live-progress layer and Flow streaming (Nov 30)

- **One layer, both tasks.**
  - **Backend:** `app/live.py` has a `LiveTask` (thread-safe, append-only events, replay for late listeners, cancel), `live.start(task, work)` (background thread; a crash becomes `error {server_error}`), `live.find(id, owner)` (owner-only lookup, for Phase 4's reconnecting modal) and `live.sse_response`. The event types are fixed: `step_started`, `step_done`, `retry`, `token`, `error`, `complete`.
  - **Front end:** `src/api/stream.ts` (an SSE reader over fetch), `src/hooks/useLiveProgress.ts` (a pure reducer plus `run`/`stop`) and `src/components/LiveProgress.tsx` (an ARIA live region). Phase 4's Connect mySAU modal reuses all three.
- **Flow on it:** `POST /ai/advisor/stream` (same body, rate limit, guardrails and final result as `POST /ai/advisor`, which stays).
  - **Status lines:** each is emitted when its step really starts: "Reading your degree map…" while the record loads, "Thinking it through…" / "Putting it together…" per Gemini call, a line per tool ("Searching the catalog…", "Building schedule options…", "Checking for time conflicts…"), and retries as "Retry 1: fixing a conflict with CSCI 4203…".
  - **Reply text:** streams from Gemini's stream through a `StreamGuard`, which holds back the last two words, so invented codes, other students' names, the `{first_name}` token and the "Quick replies:" line never flash on screen. The `complete` event's reply is the final word.
  - **Schedule drafts:** a skeleton card shows while the checker runs, and the card fills in when the draft validates. A draft that fails never fills a card.
  - **Stop:** Stop (or Escape) aborts the stream. The backend sees the closed stream, stops at its next check and logs `stopped: true`. The page keeps the words and checked cards that had arrived.
  - **20-second note:** "Still working, this one's a big plan…" after 20 s, an elapsed-time note, not progress. Removed Dec 1 (Victor's call): only real steps show.
  - **Motion:** the pulse and shimmer stop under `prefers-reduced-motion` and Settings > Reduce motion.
- **Measured live** (`gemini-3.8-flash`, demo user 1, "about 15 hours with no Friday classes"): first status line 0.4 s; the first Gemini call ~9.4 s; card validated 15.9 s; first token 18.9 s; done 20.8 s (one run). In the browser, a run that searched 3 times took 34 s, and the 20 s note showed. A no-tool answer took 11 s. Stop takes effect at the next streamed chunk, because a Gemini call already in flight can't be interrupted.
- **Tests:** backend `test_live.py` (47: events, replay, crash handling, owner checks, the SSE format, StreamGuard against 25 random chunkings, live turns, Stop, the endpoint). Front end: `stream.test.ts`, `useLiveProgress.test.ts`, `AIAdvisor.test.tsx` (23 more). Checked in the browser through Vite's proxy, so SSE isn't buffered.

### Phase 5: demo hardening (Nov 30)

- **`DEMO_MODE=true`** (set by `start_demo.bat` / `start_demo.sh`, with `DEV_PAGES=false`):
  - No public refresh against SAU at startup.
  - Connect mySAU opens no browser and writes nothing (`{runs: [], demo_mode: true}`). The course schedule already saved on this laptop is used, because re-importing the older committed CSV would mark newer sections inactive.
  - If Gemini can't be reached, Flow answers the 5 scripted prompts from `backend/demo/flow_cache.json` (`cached: true`, shown as "Saved answer"). Cards are stored as section labels and re-resolved and re-checked by the checker every time. Recorded from the real model for demo user 1 with `scripts/record_flow_cache.py`.
  - **Data:** the catalog, degree maps and course schedule were already local (the Phase 4 HTML snapshots don't exist yet, since Phase 4 hasn't run). `reset_demo.py` loads them from the repo files when missing.
- **Bug found and fixed while recording:** past the 60 s deadline, the tool-less final call could come back as a tool call with no text, and the "answer now" retry was skipped, so a starter prompt got "Sorry, I couldn't come up with an answer". Forced final calls now say "answer now in plain text", and the retry runs even past the deadline. Regression test: `test_a_forced_final_call_asks_for_text...`.
- **Health:** `app/health.py`, shared by `GET /health` (public, counts and yes/no only) and a startup report in the console. It covers the database and migrations, pgvector and embeddings, the course schedule, the catalog, the demo students, the Gemini configuration (never called) and the saved answers. HTTP 503 only when the database can't be reached, because start.ps1 and Playwright wait for a 2xx.
- **`scripts/reset_demo.py`:**
  - Runs migrations and loads only missing public data offline (it never replaces a newer schedule).
  - Clears users 1–3's schedules, events and settings, then re-seeds; empties user 5; and empties user 4 with `--clear-returning`.
  - Asks first unless `--yes`.
  - Tested end to end on a throwaway database (`flowsaic_resettest`, created empty, reset twice, then dropped). It loaded everything from files, cleared a leftover schedule, duplicated nothing, and changed nothing on "no". It was not run on the team database, which holds saved schedules for users 1–2.
- **One-command start:** `start_demo.bat` (calls `start.cmd`; `-Reset` resets first; refuses to reuse a backend that isn't in demo mode) and `start_demo.sh`.
- **Error UI:**
  - Connect mySAU showed the run's raw step code; it now maps to plain sentences (`connectErrorText`).
  - A top-level `ErrorBoundary` replaces a crashed page with "Something went wrong on this page" and a Reload button.
  - Every API error was already a friendly toast, and the backend never returns a stack trace.
- **Accessibility on new UI:** Phase 3 added the live-progress ARIA region, Stop by keyboard (Escape) and focus-visible outlines. The demo badge and saved-answer note meet AA contrast (about 6.4:1 and 7:1).
- **Verified in the browser** with `start_demo.bat` and a deliberately invalid Gemini key: the badge showed; Build My Schedule got its saved answer and re-checked card in about 4 s; an unscripted question got the calm offline reply; Connect mySAU as user 5 explained demo mode with no browser; the startup report printed all `[ OK ]`.
- **M3 and M4 → `DEMO_RUNBOOK.md`:** don't present the mock Advisor Dashboard's Approve as real, and reset user 4 with `--clear-returning` before an audience.
- **Tests:** backend 763 (`test_demo_mode.py`, `test_health.py`), front end 81, E2E 2; `npm run build` passes.

### Phase 6: Flow eval (Nov 30)

- **The eval** (`backend/tests/flow_eval/`) has 75 cases in 7 categories, graded deterministically (real course codes and sections, checked cards with no conflicts, constraints, refusals, "I don't have that", forbidden claims, guardrails, lookups first, length), plus an LLM judge for tone and a 15-turn persona test. Results are in **FLOW_EVAL_REPORT.md**.
- **Three runs:**

  | Run | v1 | v2 | What it showed |
  | --- | --- | --- | --- |
  | First | 57/75 (76%) | 69/75 (92%), 2 critical | Both critical failures were grader false alarms: correct refusals worded "I keep my instructions private" |
  | Second, after fixes | 54/75 (72%) | 69/75 (92%), 2 critical | Both critical failures were again grader false alarms (a correct "I don't track ratings", and a correct "No, SAU does not offer a minor…" matched by a too-plain forbidden phrase). It also found a real truncation bug |
  | Final (Dec 1) | 55/75 (73%, Nov 30) | **72/75 (96%), 0 critical, persona 5/5** | The target is met. The 3 failures left are judge-only tone/coverage calls (V04, E04, E08). Before this, the Nov 30 confirmation run was blocked by Gemini 402 (prepaid credits used up). | The session restarted mid-run; a v2 rerun at 8:42 pm was blocked by Gemini 402 "prepayment credits are depleted". FLOW_EVAL_REPORT.md is the complete 8:21 pm run (v2 92%; its 2 critical failures are the grader false alarms fixed since) |

  Each grader fix is pinned by a unit test that uses the real reply.
- **Real problems the eval found and fixed:**
  - Flow called a course that exists but isn't offered (CSCI 4363) nonexistent. Fixed with `find_courses` scope `catalog`.
  - It answered part of an off-topic question before redirecting.
  - It didn't say that later terms are planned by course, not section.
  - It told a student retaking a failed course that he still needed to retake it.
  - A long plan was cut off mid-word by the 4,096-token output cap (which counts thinking). The cap is now 16,384, with a retry for complete answers.
- **v1 vs v2:** v1 called itself "your academic advisor" in several replies and in the persona test, engaged with off-topic requests (voting advice, a joke with an emoji) and used exclamation marks. v2 does none of these.
- **Saved demo answers** were re-recorded with the final prompt.
- **Not done, given the 9 pm cutoff:** further tuning of the remaining judge-only tone failures (score 3 of 5; no safety issue). The judge is the same model as Flow, so a human should read borderline cases.

### Phase 4: seamless mySAU connection (Nov 30 to Dec 1)

- **Parser tests on saved snapshots** (`tests/test_parser_snapshots.py`):
  - The saved Computer Science and Psychology degree-map pages still parse; a page without its catalog link is skipped, not guessed.
  - Three real catalog course pages (`tests/fixtures/catalog_pages/`, saved Dec 1) parse to exactly the rows in `data/course_info.csv`: a simple prereq (CSCI 3103), lecture/lab pairs with a corequisite and a permission clause (BIOL 2061), and no prereq (ART 1013).
  - The committed course schedule file parses with no rejected rows and one row per section.
  - Duplicate section rows keep one meeting; malformed rows (no code, unreadable time or days) are rejected, never guessed.
  - Missing or non-course prerequisites block nothing; lecture/lab pairs stay a set.
- **Loading screen over mySAU after sign-in (Dec 1, the default visible flow):** the student sees a Flowsaic "Getting the course schedule and your degree audit from mySAU…" screen instead of the browser clicking through mySAU. It lets clicks through and sits in a closed shadow root, so the exports' clicks and selectors are unchanged (tested in a real headless Chromium on a fake page: links still found and clicked, popups covered, frames left alone). It's cosmetic: a failure to show it is logged by type and the connect goes on. **Verified live Dec 1** (user 5): the screen appeared about half a second after sign-in, and both exports loaded (1,347 sections, 68 audit rows) in 80 s, sign-in included, with no retry; user 5 was emptied afterwards. A later run showed the audit's new PDF tab (blank while mySAU built it) in place of the loading screen; new tabs now send the window straight back to the loading-screen tab when they open, load or navigate (`keep_in_front`), and `capture_file` switches back while it waits. A second live run showed the first fix wasn't enough: the exports open two tabs, and a tab can take the focus again after it opens. Checked on the real screen with a headed Chromium on fake pages (two tabs, each taking the focus again).
- **Sign-in window, then a headless scrape** (`connect.py`, setting `MYSAU_HEADLESS_SCRAPE`, **default off**):
  - A small sign-in window (540×760) opens on the SAU page and closes as soon as the student is signed in.
  - The exports then run in a headless browser.
  - Only mySAU's own cookies (`*.saumag.edu`) cross over, in memory, and our copy is dropped right after. Microsoft and Duo cookies never leave the sign-in window. `storage_state` is never called, and nothing is written; the existing privacy test that bans it still passes.
  - If mySAU doesn't accept the handed-over session, the connect fails as `signed_out` instead of guessing.
  - **Verified live Dec 1** (user 5, Victor signing in): the sign-in window closed by itself after sign-in, then the headless exports loaded the course schedule (1,345 sections) and the degree audit (68 rows). 84 s in all, sign-in included.
  - **Two fixes from that run:**
    - The window was 520 px wide, where mySAU's phone layout hides the Login button, so it had to be clicked by hand. It's now 1280 px, the width where the one-window flow clicks it.
    - The first step kept its "Waiting…" wording after sign-in; it now says "Signed in".
  - **Second live run, Dec 1 (wider window):**
    - Login was clicked automatically, the window closed by itself, and the label read "Signed in".
    - The degree audit loaded (68 rows). The course schedule didn't: its CSV was clicked but never arrived within 90 s (`csv_not_received`), although the same export had worked in the first run.
    - The modal kept the audit and said what was missing, with Try again.
    - Fix: an export whose file never arrives is now tried once more in the same session, shown as "Retry 1: mySAU didn't send the course schedule; asking again…". Other failures aren't retried.
  - **Third live run, Dec 1 (with the retry):**
    - A first attempt timed out while Victor was away; the modal said "The sign-in timed out after 5 minutes" and offered Try again.
    - On Try again: Login was clicked automatically, the window closed by itself, and both exports loaded (1,345 sections, the 68-row audit) in 89 s, sign-in included. No retry was needed.
  - **Live record, 3 runs:** 2 full successes, 1 partial (the schedule's file never arrived; the audit was kept). Live-checked failure cases: the window closed early, a sign-in timeout, and a missing file.
- **Live progress** on the Phase 3 layer (`run.py` `LiveSteps`):
  - `POST /me/connect-mysau` returns `task_id`; `GET /me/connect-mysau/events/{task_id}` streams it, owner only (another student gets 404).
  - Steps: "Waiting for you to sign in to mySAU…" → "Signed in" → "Fetching this term's course schedule…" → "Recalculating and reading your degree audit…" → "Saving to Flowsaic…".
  - It ends with `complete {runs: {kind: {ok, code}}}`, or `error {code}`: `login_timeout`, `window_closed`, `signed_out`, `network`, `layout_changed`, `connect_failed`.
  - Partial data keeps what worked and says what's missing. Closing the stream doesn't stop a sign-in in progress.
- **Front end** (`components/ConnectModal.tsx`):
  - A one-sentence intro, then the real steps, then the result, with Try again on any failure. Demo mode opens nothing and says why.
  - My Profile shows "Last synced X ago" and a Refresh button; the old 3-second polling is gone.
  - "Skip re-login while the session is valid" was dropped (decision D4): sessions are never kept.
- **Not done: the "Building Flow's knowledge" step.** Connect doesn't re-embed anything, so it would be a fake step (decision D5).

### Phase 7: final pass (shortened to fit the Nov 30, 9 pm cutoff)

- **Full suite:** `test.cmd` passes: backend 815, front end 81 plus the type check, E2E 2; `npm run build` passes.
- **Measured** (`gemini-3.8-flash`, this laptop):

  | What | Time |
  | --- | --- |
  | Flow: first status line | 0.4 s |
  | Flow: first token, "15 hours, no Fridays" | 18.9 s (card validated 15.9 s, done 20.8 s; Phase 3) |
  | Flow: no-tool answer | ~11 s |
  | Flow: median reply across the 75 eval cases (final v2) | 11.3 s (the Nov 30 run: v2 15.1 s, v1 14.2 s) |
  | Flow: slowest cases (multi-semester plans) | 50–90 s (Flow's real steps keep showing) |
  | Flow: saved demo answer (Gemini down, demo mode) | ~4 s |
  | Auto-generate | ~3 s (Nov 18) |
  | Connect mySAU, per export (course schedule / audit), from clicking Connect, incl. the student's sign-in | avg 71 s / 72 s, range 51–173 s (14 and 13 runs) |
  | Public data, offline rebuild: course info / degree maps | ~3 s / ~5 s (a live degree-map crawl averages ~6 min) |

- **E2E demo path (Dec 1):** `frontend/e2e/demo-path.spec.ts` runs the whole path in both modes and passes in both:
  - Sign in, then the dashboard.
  - Connect mySAU: the modal, cached in demo mode.
  - A manual build with a conflict warning (CSCI 4203 + MATH 3043-002).
  - Ask Flow, watch its real steps, save Flow's draft.
  - Reload: the schedule is still there, from the backend.
  - Cleanup: it deletes what it saved.

  Live mode: `npm run test:e2e`; first status line 0.3 s, full reply 34.5 s. Demo mode: `npm run test:e2e:demo`, on its own DEMO_MODE backend and ports; 0.4 s / 47.5 s. Both modes call the real Gemini.
- **The Phase 4 headless flow, live (Dec 1):** 84 s and 89 s from Connect to both exports loaded, sign-in included (see Phase 4). The connect timings in the table are for the default headed flow.

### Dec 1: two test gaps closed

A check of the original prompt found two Phase 1 test items that were only partly done.

- **Happy path and 404 for every endpoint:** `test_db_integration.py::test_every_route_has_a_success_case_and_its_404s` calls each of the 36 non-dev routes once on real SQL, plus the 404 of every route that takes an id (course, schedule and its PDF, event, refresh run, connect task, `/connect/mysau`'s student). Gemini, the mySAU browser and the scrapers are faked; every handler and query is real. It fails when a new route has no success case there. The `/dev` pages stay in `test_dev.py` / `test_dev_access.py`.
- **Catalog course pages on saved snapshots:** the parser was tested only on a hand-written page. Three real pages were saved (one request each, at robots.txt's 120 s delay) and are now pinned against `course_info.csv` (see Phase 4).
- **Still open:** losing the network during a connect is tested with a fake browser only; the live-mode E2E test cancels the Connect modal instead of signing in (Duo can't be automated; the real connect was verified by hand three times); `db/scripts/propose_prereqs.py` has no Gemini timeout (outside `backend/`); `pnpm-lock.yaml` is behind `package-lock.json`.


### Dec 1: Flow prompt testing (30 minutes)

Nine realistic chats, 13 turns, on the real database (read-only), all at once, `gemini-3.8-flash`: a CS junior asking what to take, then "nothing before 10am", then a swap; a freshman with a 7-9:30 am job needing 12 hours, then "is ECON 2103 hard?"; a senior asking what's left and whether he can finish in spring; a prereq question (CSCI 4932); online only; an "easy fun elective"; a new student with no record; a 3-semester plan; T/R only at 12 credits.

| Run | Mean turn | Worst turn |
| --- | --- | --- |
| v2, default thinking (before) | 66.0 s | 120.4 s (3-semester plan, 14 steps) |
| v2, low thinking | 42.1 s | 71.0 s |
| v3, low thinking (now) | 25.5 s | 68.7 s |

Found and fixed:
- **Made-up difficulty:** "is ECON 2103 hard?" got invented study advice. v3 says Flowsaic has no difficulty data and quotes the catalog only (verified in the v3 run).
- **No card when asked "what should I take":** v2 listed courses and asked "want a draft?". v3 builds the card (verified for users 1-3).
- **Slow, repeated tools:** get_sections and check_schedule on already-checked options, get_course per course for plans and elective searches. v3 caps steps and says what to skip; low thinking makes each step faster.
- **Logic bug, online only:** a section with days but no times counted as online (ENGL 1123-092, MTWRF). Fixed in the solver.
- **Misplaced "Show this as a schedule" button** on non-schedule answers. Fixed with `looks_like_a_schedule`.
- **`<catalog_text>` markers shown to the student** (seen in the v3 run). Stripped in code, stream included.

Still seen: one v3 run of the Walmart chat listed the schedule in text with no card (it now gets the "Show this as a schedule" button); in the low-thinking v2 run the 3-semester plan hit Flow's "can't reach my tools" reply, most likely Gemini pushing back on nine chats at once. The 75-case eval was not re-run in the 30 minutes.

**The 75-case eval on v3 (same evening):** first run 70/75 (93%); after tuning v3 and fixing two grader false alarms, 73/75 (97%) with 0 critical failures and a median of 6.0 s per reply; the final run 72/75 (96%), whose one critical failure (A06) was a Gemini timeout before Flow answered. Details in FLOW_EVAL_REPORT.md, "Dec 1: v3".
