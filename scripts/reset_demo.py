"""Put Flowsaic back into a clean demo state in one command (Phase 5).

What it does, in order:
1. Brings the tables up to date (alembic upgrade head; migrations only, nothing is dropped).
2. Loads any public data that is MISSING from the files in the repo, with no requests to SAU:
   the course catalog (data/course_info.csv), the degree maps (data/raw/degree_maps/, offline)
   and, only if there is no course schedule at all, the saved one (data/sections_spring_2027.csv).
   Data that is already there is left alone, so a newer live mySAU export is never replaced
   by the older saved file.
3. Empties demo users 1-3's saved schedules, calendar events and settings, then re-seeds them
   (their courses, seeded commitments and preferences), and empties user 5. User 4 keeps its
   data unless you add --clear-returning.
4. Prints the startup check.

It asks before changing anything, unless you pass --yes. Course descriptions are embedded for
search by setup.cmd (that needs Gemini); this script never calls Gemini.

Run from backend/:   uv run python ..\\scripts\\reset_demo.py
                     uv run python ..\\scripts\\reset_demo.py --yes --clear-returning
"""

import argparse
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from sqlalchemy import delete, func, select  # noqa: E402

from app import demo_seed, health  # noqa: E402
from app.config import REPO_DIR  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import CalendarEvent, Course, DegreePlan, Schedule, Section, Student, StudentSettings, Term  # noqa: E402

SAVED_SECTIONS = REPO_DIR / "data" / "sections_spring_2027.csv"
COURSE_INFO = REPO_DIR / "data" / "course_info.csv"


def confirm(clear_returning: bool) -> bool:
    """Say exactly what will be deleted, and ask."""
    print("This resets the demo on this laptop:")
    print("  - deletes demo users 1-3's saved schedules, calendar events and settings, then re-seeds them")
    print("  - empties user 5 (New Student)")
    print("  - empties user 4 (Returning Student) and its mySAU data" if clear_returning
          else "  - keeps user 4 (Returning Student) as it is")
    print("  - loads only public data that is missing; nothing else is deleted, no table is dropped")
    return input("Type yes to continue: ").strip().lower() == "yes"


def migrate() -> None:
    print("Tables: alembic upgrade head")
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND,
                            capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit("The tables couldn't be updated. Is Docker running? (start.cmd starts it.)\n" + result.stderr[-1500:])


def load_missing_public_data() -> None:
    """Fill in only what's missing, from files in the repo (no requests to SAU)."""
    with SessionLocal() as session:
        described = session.scalar(select(func.count()).select_from(Course).where(Course.description.is_not(None))) or 0
        plans = session.scalar(select(func.count()).select_from(DegreePlan)) or 0
        term = session.scalar(select(Term.id).where(Term.is_current_registration.is_(True)))
        sections = session.scalar(select(func.count()).select_from(Section).where(Section.term_id == term)) if term else 0
    if not described:
        from app.course_load import load_course_info_csv

        print(f"Catalog: loading {COURSE_INFO.name}")
        load_course_info_csv(COURSE_INFO)
    else:
        print(f"Catalog: already loaded ({described:,} courses with descriptions)")
    if not plans:
        from app.catalog.degree_maps import refresh_degree_maps

        print("Degree maps: rebuilding from the saved pages (offline)")
        refresh_degree_maps(offline=True, log_line=lambda line: None)
    else:
        print(f"Degree maps: already loaded ({plans} plans)")
    if not sections:
        from app.mysau.sections_import import import_export_bytes

        print(f"Course schedule: loading the saved {SAVED_SECTIONS.name}")
        import_export_bytes(SAVED_SECTIONS.read_bytes())
    else:
        print(f"Course schedule: already loaded ({sections:,} sections); left as is")


def reset_students(clear_returning: bool) -> None:
    emails = [s.email for s in demo_seed.DEMO_STUDENTS]
    with SessionLocal() as session, session.begin():
        ids = list(session.scalars(select(Student.id).where(Student.email.in_(emails))))
        for model in (Schedule, CalendarEvent, StudentSettings):  # schedule sections go with their schedule
            session.execute(delete(model).where(model.student_id.in_(ids)))
    seeded = demo_seed.seed_demo_students(clear_returning=clear_returning)  # also empties user 5
    for student in seeded:
        print(f"Student: {student.name} ({student.classification or 'no plan yet'})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Put Flowsaic back into a clean demo state.")
    parser.add_argument("--yes", action="store_true", help="don't ask first")
    parser.add_argument("--clear-returning", action="store_true", help="also empty user 4 and its mySAU data")
    args = parser.parse_args()
    if not args.yes and not confirm(args.clear_returning):
        sys.exit("Nothing was changed.")
    migrate()
    load_missing_public_data()
    try:
        reset_students(args.clear_returning)
    except demo_seed.SeedError as error:
        sys.exit(f"The demo students couldn't be seeded: {error}")
    print(health.report(health.run_checks()))
    print("Done. Signed-in browsers keep their session; sign out and back in to see the fresh data.")


if __name__ == "__main__":
    main()
