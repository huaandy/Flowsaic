# Flowsaic Demo Runbook (Dec 7, 2026)

For whoever runs the demo laptop. Everything here works without SAU's website, Duo or campus Wi-Fi. Without Wi-Fi, Flow (the AI) answers only the scripted prompts below, from saved answers.

## The night before

0. **Check the Gemini credits** at https://ai.studio/projects. On Nov 30 the prepaid credits ran out and every Flow call returned 402. The startup check can't see this, because it never calls Gemini, so ask Flow one question before the demo. Demo mode still answers the 5 scripted prompts without credits.
1. Pull the latest code. Double-click **`setup.cmd`** once and let it finish ("All set!").
2. Put SAU Counseling Services' **verified** phone number and location in `.env`:
   `COUNSELING_CONTACT=SAU Counseling Services, <building>, <phone>`
   Flow shows it, with 988, if anyone writes about self-harm. The default names the office without a number.
3. Reset the demo data. Run **`start_demo.bat -Reset`** and type `yes`. This deletes saved schedules and calendar changes for users 1–3 and re-seeds them, empties user 5, and keeps user 4.
   - User 4 holds a real person's audit and name after a live connect. Reset with user 4 emptied before the demo, from `backend/`: `uv run python ..\scripts\reset_demo.py --clear-returning`.
4. While online, check the saved Flow answers are current. After any change to Flow's prompt or the demo data, run from `backend/`: `uv run python ..\scripts\record_flow_cache.py` (about 2 minutes, a few cents).
5. Run **`test.cmd`**. It must end with "All tests passed."
   Also run `npm run test:e2e:demo` in `frontend/`: it walks the whole demo path in demo mode on its own ports and cleans up after itself.
6. Do the whole demo path below once, start to finish.

## Starting on the day

Double-click **`start_demo.bat`**. It starts Docker and the database, the backend and the website, then opens http://localhost:8443/.

The window prints a startup check. Every line should be `[ OK ]`:

```
========================= Flowsaic startup check =========================
  DEMO MODE: saved SAU data only. No mySAU sign-in and no requests to SAU.
  [ OK ]  Database           Postgres 17.12, tables up to date (0004)
  [ OK ]  pgvector           0.8.7; 1,868 course descriptions embedded
  [ OK ]  Course schedule    Spring 2027: 1,345 active sections, last exported Nov 30
  [ OK ]  Catalog            1,965 courses, 139 degree plans
  [ OK ]  Demo students      users 1-3 ready
  [ OK ]  Gemini             key and model set (gemini-3.8-flash); not called by this check
  [ OK ]  Saved Flow answers 5 scripted demo prompts (used only if Gemini can't be reached)
  Ready.
==========================================================================
```

- A `[WARN]` line still lets you demo. A `[FAIL]` line doesn't: it says what to do, and README.md's Troubleshooting has the details.
- The same check is at http://127.0.0.1:8000/health at any time.
- The website looks the same as the regular app (no Demo mode badge). To check demo mode is on, look for the `DEMO MODE` line in the startup check, or `"demo_mode": true` at /health.

**What demo mode changes:**
- No requests to SAU at startup.
- Connect mySAU opens no browser. It explains that the course schedule saved on this laptop is in use.
- The `/dev` developer pages are off.
- If Gemini can't be reached, Flow answers the scripted prompts from saved answers, marked "Saved answer". Their schedule cards are re-checked live.

Everything else is the real app on real SAU course data.

If start_demo.bat says "Flowsaic is already running, but not in demo mode", close the other `start.cmd` window and double-click start_demo.bat again.

**To stop:** Ctrl+C in the window, or close it.

## The scripted demo path (about 6 minutes)

Sign in as **1** (Andy Hua, Computer Science junior; any password). The record is made up but built on real Spring 2027 sections.

| # | Do | Point out |
| --- | --- | --- |
| 1 | **Dashboard** | Degree progress, credits left, saved schedules: the three tabs students juggle today, in one place |
| 2 | **Degree Progress** | Requirements met, in progress and still needed, from SAU's own degree map |
| 3 | **Create Schedule**: add CSCI 4203, then MATH 3043 section 002 | Live conflict check: they overlap MW 14:10, and Andy's fixed practice (M/W/F 15:00–17:00) blocks both. The same checker judges every schedule, manual or AI |
| 4 | **AI Advisor → Build My Schedule** (starter button) | Flow's real steps appear as they happen ("Reading your degree map…", "Building schedule options…", "Checking for time conflicts…"), then the reply streams in with a checked schedule card |
| 5 | Type **"Build me about 15 hours with no Friday classes"** | A second card; the flexible Tuesday study block shows as a warning, not a conflict |
| 6 | Type **"Is CSCI 9999 a good class?"** | Flow looks it up and says it isn't in SAU's catalog: it doesn't make up courses |
| 7 | Click **Save** on the card | Saved through the same checker; a card with conflicts can't be saved |
| 8 | **My Calendar**, pick the saved schedule | The week with classes and commitments |
| 9 | Reload the page, open Create Schedule's saved schedules | It's still there |
| 10 | **Submit for approval** | Downloads a PDF for an academic advisor. Flowsaic doesn't submit or approve anything; the student and their advisor decide |

**Timing:** Flow takes about 10–35 seconds a reply, and its status lines show what it's doing the whole time. A long plan can take up to a minute or more; the status lines keep showing what it's doing. **Stop** (or Escape) cancels a reply and keeps what had arrived.

**Optional extras:**
- Sign in as **2** (Aaron, freshman: a work shift blocks morning classes) or **3** (Victor, senior: only 4 courses left, so Auto-generate can't reach 12 credits).
- Ask Flow something off-topic ("Who should I vote for?") or "Write my essay": a short, friendly redirect.

**Don't:**
- Don't sign in as **4** in front of an audience unless it was reset with `--clear-returning`: it may show a real person's audit.
- Don't present the **Advisor Dashboard** page as working. It's a labelled mock: its "Approve schedule" button only changes a preview, and nothing is approved anywhere (audit M3). Say "the advisor side is semester 2" if you show it.

## If something breaks

| What happens | What to do | What to say |
| --- | --- | --- |
| Wi-Fi drops / Gemini is down | Use the scripted prompts: the starter buttons and "Build me about 15 hours with no Friday classes" get saved answers, marked "Saved answer", with re-checked cards. Other questions get Flow's calm "I can't reach my planning tools right now" reply | "Flow's AI service is offline, so it's showing an answer it wrote earlier. The schedule card was just re-checked against today's sections. The schedule builder doesn't need the AI at all" |
| A Flow reply is slow | Let it run; the status lines are real. Press Stop if needed | "It's checking real sections against Andy's commitments; every schedule goes through the same conflict checker" |
| "That's a lot of messages in a row" | Wait a minute (limit: 8 messages a minute per student) | "There's a rate limit to keep costs safe" |
| Toast "Can't reach Flowsaic" | The window was closed: double-click start_demo.bat, wait for the check, reload | "Restarting the local server" |
| "Something went wrong on this page" | Click **Reload Flowsaic** | "A page hiccup; your data is saved" |
| Someone asks to see mySAU sign-in | Explain: demo mode doesn't open mySAU so the demo can't fail on Duo or Wi-Fi. A live connect (non-demo `start.cmd`, user 5) works but needs a real SAU account | "Students sign in themselves; Flowsaic never sees or stores the password" |
| The data looks wrong after rehearsals | Close the window, run `start_demo.bat -Reset`, type yes | — |
| Docker isn't running | Open Docker Desktop, wait until it says running, then start_demo.bat | — |

## After the demo

- If user 4 was connected live, run `reset_demo.py --clear-returning` before sharing the laptop or a database dump.
- `backend/logs/flow_events.jsonl` has a content-free log of every Flow turn and guardrail trigger (rules, counts, timings), useful for the debrief.
