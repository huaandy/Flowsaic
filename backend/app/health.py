"""Health checks (Phase 5): one list of checks shared by GET /health and the startup report
printed in the start.cmd window, so the presenter knows before the demo whether everything is
there: the database and its tables, pgvector, Gemini, the course data, the demo students and
(in demo mode) Flow's saved answers.

Only counts, versions and yes/no answers: never a secret, a key, a student's name or an email.
Gemini is checked for configuration only (no paid call on every health check).
"""

from dataclasses import dataclass

from sqlalchemy import func, select, text

from app import demo_cache, demo_seed
from app.config import BACKEND_DIR, get_settings
from app.db import SessionLocal
from app.models import Course, DegreePlan, DocChunk, RefreshRun, Section, Student, Term


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    critical: bool = False  # a failed critical check means the demo can't run


def _alembic_head() -> str | None:
    """The newest migration in backend/alembic (what `alembic upgrade head` would apply)."""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        return ScriptDirectory.from_config(Config(str(BACKEND_DIR / "alembic.ini"))).get_current_head()
    except Exception:
        return None


def run_checks() -> list[Check]:
    """Every check, in the order the report prints them. Never raises."""
    settings = get_settings()
    checks: list[Check] = []
    try:
        with SessionLocal() as session:
            version = session.scalar(text("SHOW server_version")) or "?"
            current = session.scalar(text("SELECT version_num FROM alembic_version"))
            head = _alembic_head()
            up_to_date = head is None or current == head
            checks.append(Check("Database", up_to_date,
                                f"Postgres {version.split()[0]}, tables up to date ({current})" if up_to_date
                                else f"tables are behind ({current}, newest {head}): run start.cmd or alembic upgrade head",
                                critical=True))

            vector = session.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
            chunks = session.scalar(select(func.count()).select_from(DocChunk)) or 0
            checks.append(Check("pgvector", bool(vector and chunks),
                                f"{vector}; {chunks:,} course descriptions embedded" if vector and chunks
                                else ("not installed" if not vector else
                                      "no embedded descriptions: search uses text matches only (run setup.cmd)")))

            term = session.scalar(select(Term).where(Term.is_current_registration.is_(True)))
            sections = session.scalar(select(func.count()).select_from(Section).where(
                Section.active.is_(True), Section.term_id == term.id)) if term else 0
            exported = session.scalar(select(func.max(RefreshRun.finished_at)).where(
                RefreshRun.kind == "sections", RefreshRun.status == "ok"))
            when = f", last exported {exported:%b %d}" if exported else ", from the saved file"
            checks.append(Check("Course schedule", bool(term and sections),
                                f"{term.name}: {sections:,} active sections{when}" if term and sections
                                else "no current term or sections: run setup.cmd", critical=True))

            courses = session.scalar(select(func.count()).select_from(Course)) or 0
            plans = session.scalar(select(func.count()).select_from(DegreePlan)) or 0
            checks.append(Check("Catalog", courses > 0 and plans > 0,
                                f"{courses:,} courses, {plans} degree plans" if courses and plans
                                else "courses or degree plans missing: run setup.cmd", critical=True))

            demo = [s.email for s in demo_seed.DEMO_STUDENTS]
            found = session.scalar(select(func.count()).select_from(Student).where(
                Student.email.in_(demo), Student.degree_plan_id.is_not(None))) or 0
            checks.append(Check("Demo students", found == len(demo),
                                f"users 1-{len(demo)} ready" if found == len(demo)
                                else f"{found} of {len(demo)} demo students: run scripts/reset_demo.py", critical=True))
    except Exception as error:  # the database is down or unreachable: the one thing nothing works without
        checks.insert(0, Check("Database", False, f"can't connect ({type(error).__name__}): is Docker running?",
                               critical=True))

    gemini_ready = bool(settings.gemini_api_key and settings.gemini_model)
    saved = len(demo_cache.load()["answers"])
    offline = (f"Flow answers {saved} scripted demo prompts from saved answers" if settings.demo_mode and saved
               else "Flow gives its 'can't reach my tools' reply; manual scheduling still works")
    checks.append(Check("Gemini", gemini_ready,
                        f"key and model set ({settings.gemini_model}); not called by this check" if gemini_ready
                        else f"no API key or model in .env: {offline}"))
    if settings.demo_mode:
        checks.append(Check("Saved Flow answers", saved > 0,
                            f"{saved} scripted demo prompts (used only if Gemini can't be reached)" if saved
                            else "none: run scripts/record_flow_cache.py while online"))
    return checks


def summary(checks: list[Check]) -> dict:
    """GET /health's body: overall status plus each check."""
    if any(not c.ok and c.critical for c in checks):
        status = "down"
    elif all(c.ok for c in checks):
        status = "ok"
    else:
        status = "degraded"
    return {"status": status, "demo_mode": get_settings().demo_mode,
            "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in checks]}


def report(checks: list[Check]) -> str:
    """The startup report for the console. Plain ASCII: the Windows console can't show symbols."""
    settings = get_settings()
    lines = ["", "=" * 25 + " Flowsaic startup check " + "=" * 25]
    if settings.demo_mode:
        lines.append("  DEMO MODE: saved SAU data only. No mySAU sign-in and no requests to SAU.")
    for c in checks:
        mark = "[ OK ]" if c.ok else ("[FAIL]" if c.critical else "[WARN]")
        lines.append(f"  {mark}  {c.name:<19}{c.detail}".encode("ascii", "replace").decode())
    state = summary(checks)["status"]
    lines.append({"ok": "  Ready.", "degraded": "  Ready, with the warnings above.",
                  "down": "  NOT READY: fix the [FAIL] lines above (README.md, Troubleshooting)."}[state])
    lines.append("=" * 74)
    return "\n".join(lines)
