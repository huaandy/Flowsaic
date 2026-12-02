"""Real-SQL tests for the stable core (AUDIT.md Phase 1): schedule CRUD, student scoping, and the
happy path / 404 of the main endpoints, through the real routers and queries.

Safety:
- They run against a SEPARATE database, `flowsaic_test`, in the same Docker container (created
  once and brought up to date with Alembic, i.e. migrations only). The URL must end in `_test`;
  anything else is refused, so the team's real `flowsaic` database is never touched.
- Each test runs inside one transaction that is rolled back afterwards: nothing is left behind.
- No Docker / Postgres running -> every test here is skipped (the rest of the suite still runs).
- Gemini is never called: get_client is replaced so search uses text matches only.
"""

import os
import subprocess
import sys
import uuid
from datetime import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
# The docker-compose dev credentials (dev-only, already in docker-compose.yml and .env.example).
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://flowsaic:flowsaic_dev@localhost:5433/flowsaic_test")


@pytest.fixture(scope="session")
def test_engine():
    """The flowsaic_test database, created and migrated once per test run (or skip)."""
    url = make_url(TEST_DATABASE_URL)
    if not (url.database or "").endswith("_test"):
        pytest.fail(f"TEST_DATABASE_URL must point at a *_test database, not {url.database!r}")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT",
                          connect_args={"connect_timeout": 3})
    try:
        with admin.connect() as connection:
            exists = connection.scalar(text("SELECT 1 FROM pg_database WHERE datname = :name"),
                                       {"name": url.database})
            if not exists:
                # The name was checked above and is passed as an identifier, never user input.
                connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    except Exception as error:  # Docker not running, wrong port: skip, don't fail
        pytest.skip(f"no test database ({type(error).__name__}); start Docker to run the DB tests")
    finally:
        admin.dispose()
    # Migrations only (AGENTS.md ground rule 1). A real env var beats .env, so Alembic sees the test URL.
    env = {**os.environ, "DATABASE_URL": TEST_DATABASE_URL}
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND_DIR, env=env,
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        pytest.fail("alembic upgrade head failed on flowsaic_test:\n" + result.stderr[-2000:])
    engine = create_engine(TEST_DATABASE_URL)
    yield engine
    engine.dispose()


@pytest.fixture
def db(test_engine, monkeypatch):
    """One rolled-back transaction per test. Every module's SessionLocal is pointed at it; the
    app's own commits become savepoints inside it."""
    from app import auth, db as app_db
    from app.main import app  # imports every module first, so the loop below finds them all
    from app.routers import catalog

    connection = test_engine.connect()
    outer = connection.begin()
    Session = sessionmaker(bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
    original = app_db.SessionLocal  # read once: app.db itself is patched inside the loop
    for name, module in list(sys.modules.items()):
        if (name == "app" or name.startswith("app.")) and getattr(module, "SessionLocal", None) is original:
            monkeypatch.setattr(module, "SessionLocal", Session)

    def get_test_db():
        with Session() as session:
            yield session

    app.dependency_overrides[app_db.get_db] = get_test_db

    def no_gemini(*args, **kwargs):
        raise RuntimeError("no Gemini in tests")

    monkeypatch.setattr(catalog, "get_client", no_gemini)
    catalog._described_like.cache_clear()
    sessions_before = dict(auth._sessions)
    try:
        yield Session
    finally:
        app.dependency_overrides.pop(app_db.get_db, None)
        auth._sessions.clear()
        auth._sessions.update(sessions_before)
        outer.rollback()
        connection.close()


# --- data -----------------------------------------------------------------------------------------

class World:
    """A tiny term: two students, five courses, a few sections. Ids for the tests to use."""


@pytest.fixture
def world(db):
    from app.models import CalendarEvent, CompletedCourse, Course, Section, Student, Term

    w = World()
    with db.begin() as s:
        # The test database may hold an earlier run's committed rows only if a run crashed mid-way;
        # rows here are new every test and rolled back, and unique values avoid any clash.
        tag = uuid.uuid4().hex[:6].upper()
        s.execute(text("UPDATE terms SET is_current_registration = false"))
        term = Term(code=f"TEST {tag} - Spring", name="Spring 2027", is_current_registration=True)
        other_term = Term(code=f"TEST {tag} - Fall", name="Fall 2026", is_current_registration=False)
        s.add_all([term, other_term])
        s.flush()

        def course(code, title, credits=3):
            c = Course(code=f"Z{tag[:3]} {code}", title=title, credits=credits, department="Dept of Testing",
                       description=f"{title} for testing.")
            s.add(c)
            s.flush()
            return c

        def section(c, number, days, start, end, term_id=None, active=True, enrolled=5, capacity=30):
            sec = Section(course_id=c.id, term_id=term_id or term.id, section_number=number, days=days,
                          start_time=time(*start) if start else None, end_time=time(*end) if end else None,
                          instructor="Pat Doe", enrolled=enrolled, capacity=capacity, active=active)
            s.add(sec)
            s.flush()
            return sec

        w.db101, w.db201, w.alg = course("1013", "Databases"), course("2013", "Networks"), course("3013", "Algorithms")
        w.lab = course("1011", "Databases Lab", credits=1)
        w.gone = course("4013", "Retired Topics")
        w.s_db = section(w.db101, "001", "MW", (10, 0), (11, 15))
        w.s_net = section(w.db201, "001", "MW", (10, 30), (11, 45))  # overlaps s_db
        w.s_net_late = section(w.db201, "002", "TR", (14, 0), (15, 15))
        w.s_alg = section(w.alg, "001", None, None, None)  # online
        w.s_lab = section(w.lab, "001L", "W", (13, 0), (15, 50))
        w.s_gone = section(w.gone, "001", "F", (9, 0), (9, 50))
        w.s_other_term = section(w.alg, "001", "MW", (8, 0), (8, 50), term_id=other_term.id)

        w.andy = Student(name="Test Andy", email=f"andy.{tag.lower()}@demo.flowsaic.test", password="x")
        w.bea = Student(name="Test Bea", email=f"bea.{tag.lower()}@demo.flowsaic.test", password="x")
        s.add_all([w.andy, w.bea])
        s.flush()
        s.add(CompletedCourse(student_id=w.andy.id, course_code=w.alg.code, status="completed", grade="A",
                              credits=3, term="Fall 2025"))
        # Bea works Mondays 13:00-16:00 (fixed): it must never affect Andy's checks.
        s.add(CalendarEvent(student_id=w.bea.id, title="Bea's job", day="W", start_time=time(13), end_time=time(16),
                            category="work", recurrence="weekly", priority="normal", fixed=True))
        w.term_id, w.other_term_id = term.id, other_term.id
    return w


def sign_in(student) -> TestClient:
    from app.main import app

    client = TestClient(app)
    response = client.post("/auth/login", json={"email": student.email, "password": "anything"})
    assert response.status_code == 200, response.text
    return client


def save(client, world, name, sections, source="manual"):
    return client.post("/schedules", json={"name": name, "term_id": str(world.term_id),
                                           "section_ids": [str(s.id) for s in sections], "source": source})


# --- schedule CRUD ---------------------------------------------------------------------------------

def test_create_list_view_edit_delete(world):
    andy = sign_in(world.andy)
    created = save(andy, world, "Plan A", [world.s_db, world.s_lab])
    assert created.status_code == 201, created.text
    plan = created.json()
    assert plan["credits"] == 4 and plan["section_count"] == 2 and plan["conflicts"] == []

    edited = andy.put(f"/schedules/{plan['id']}", json={"name": "Plan A (late)", "term_id": str(world.term_id),
                                                       "section_ids": [str(world.s_net_late.id)], "source": "manual"})
    assert edited.status_code == 200
    assert edited.json()["name"] == "Plan A (late)"
    assert [s["code"] for s in edited.json()["sections"]] == [world.db201.code]

    viewed = andy.get(f"/schedules/{plan['id']}").json()
    assert [s["section_number"] for s in viewed["sections"]] == ["002"]

    assert andy.delete(f"/schedules/{plan['id']}").status_code == 204
    assert andy.get(f"/schedules/{plan['id']}").json() == {"error": "schedule_not_found"}
    assert andy.delete(f"/schedules/{plan['id']}").status_code == 404


def test_several_saved_schedules_per_term(world):
    andy = sign_in(world.andy)
    for name, sections in [("Mornings", [world.s_db]), ("Afternoons", [world.s_net_late]), ("Online", [world.s_alg])]:
        assert save(andy, world, name, sections).status_code == 201
    listed = andy.get("/schedules").json()
    assert sorted(s["name"] for s in listed) == ["Afternoons", "Mornings", "Online"]
    assert {s["term"]["id"] for s in listed} == {str(world.term_id)}


def test_conflicts_block_saving_and_nothing_is_saved(world):
    andy = sign_in(world.andy)
    response = save(andy, world, "Clash", [world.s_db, world.s_net])
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "schedule_has_conflicts"
    assert [c["code"] for c in body["conflicts"]] == ["time_overlap"]
    assert andy.get("/schedules").json() == []


def test_warnings_do_not_block_saving(world):
    andy = sign_in(world.andy)
    response = save(andy, world, "Retake", [world.s_alg], source="ai")  # Andy already passed it
    assert response.status_code == 201 and response.json()["source"] == "ai"
    assert [w["code"] for w in response.json()["warnings"]] == ["already_completed"]


def test_a_schedule_whose_section_left_the_catalog_still_loads(world, db):
    from app.models import Section

    andy = sign_in(world.andy)
    plan = save(andy, world, "Before the new export", [world.s_db, world.s_gone]).json()
    with db.begin() as s:  # a newer export no longer lists it: set inactive, never deleted
        s.get(Section, world.s_gone.id).active = False

    viewed = andy.get(f"/schedules/{plan['id']}")
    assert viewed.status_code == 200
    by_code = {s["code"]: s["active"] for s in viewed.json()["sections"]}
    assert by_code == {world.db101.code: True, world.gone.code: False}
    assert andy.get("/schedules").json()[0]["section_count"] == 2
    # Saving it again with the dropped section is refused clearly; the front end leaves it out.
    resaved = andy.put(f"/schedules/{plan['id']}", json={
        "name": "Again", "term_id": str(world.term_id), "section_ids": [str(world.s_db.id), str(world.s_gone.id)]})
    assert resaved.status_code == 404 and resaved.json() == {"error": "section_not_found"}


def test_a_schedule_with_only_dropped_sections_loads_empty_checked(world, db):
    from app.models import Section

    andy = sign_in(world.andy)
    plan = save(andy, world, "All gone", [world.s_gone]).json()
    with db.begin() as s:
        s.get(Section, world.s_gone.id).active = False
    viewed = andy.get(f"/schedules/{plan['id']}").json()
    assert viewed["conflicts"] == [] and viewed["warnings"] == []
    assert [s["active"] for s in viewed["sections"]] == [False]


def test_save_errors(world):
    andy = sign_in(world.andy)
    assert save(andy, world, "Wrong term", [world.s_other_term]).json() == {"error": "section_not_in_term"}
    unknown = andy.post("/schedules", json={"name": "Ghost", "term_id": str(world.term_id),
                                            "section_ids": [str(uuid.uuid4())]})
    assert unknown.status_code == 404 and unknown.json() == {"error": "section_not_found"}
    missing = andy.put(f"/schedules/{uuid.uuid4()}", json={"name": "X", "term_id": str(world.term_id),
                                                           "section_ids": [str(world.s_db.id)]})
    assert missing.status_code == 404 and missing.json() == {"error": "schedule_not_found"}


# --- student scoping (the semester-1 stand-in for institution_id scoping, AUDIT.md D1) ---------------

def test_another_students_schedule_is_404_everywhere(world):
    andy, bea = sign_in(world.andy), sign_in(world.bea)
    plan = save(andy, world, "Andy's", [world.s_db]).json()
    body = {"name": "Mine now", "term_id": str(world.term_id), "section_ids": [str(world.s_db.id)]}
    assert bea.get(f"/schedules/{plan['id']}").json() == {"error": "schedule_not_found"}
    assert bea.put(f"/schedules/{plan['id']}", json=body).json() == {"error": "schedule_not_found"}
    assert bea.delete(f"/schedules/{plan['id']}").status_code == 404
    assert bea.get(f"/schedules/{plan['id']}/pdf").status_code == 404
    assert bea.get("/schedules").json() == []
    assert andy.get(f"/schedules/{plan['id']}").json()["name"] == "Andy's"  # untouched


def test_another_students_events_are_invisible_and_untouchable(world):
    andy, bea = sign_in(world.andy), sign_in(world.bea)
    bea_event = bea.get("/me/events").json()[0]
    assert andy.get("/me/events").json() == []
    edit = {"title": "Hijack", "day": "M", "start_time": "09:00", "end_time": "10:00"}
    assert andy.put(f"/me/events/{bea_event['id']}", json=edit).json() == {"error": "event_not_found"}
    assert andy.delete(f"/me/events/{bea_event['id']}").status_code == 404
    assert bea.get("/me/events").json()[0]["title"] == "Bea's job"


def test_checker_uses_only_the_signed_in_students_commitments(world):
    andy, bea = sign_in(world.andy), sign_in(world.bea)
    body = {"term_id": str(world.term_id), "section_ids": [str(world.s_lab.id)]}  # W 13:00-15:50
    assert andy.post("/schedules/check", json=body).json() == {"conflicts": [], "warnings": []}
    assert [c["code"] for c in bea.post("/schedules/check", json=body).json()["conflicts"]] == ["commitment_overlap"]


def test_records_are_per_student(world):
    andy, bea = sign_in(world.andy), sign_in(world.bea)
    assert [c["course_code"] for c in andy.get("/me/completed-courses").json()] == [world.alg.code]
    assert bea.get("/me/completed-courses").json() == []
    assert andy.get("/me").json()["name"] == "Test Andy" and bea.get("/me").json()["name"] == "Test Bea"


# --- happy paths and 404s for the main endpoints ----------------------------------------------------

def test_catalog_happy_paths_and_404s(world):
    andy = sign_in(world.andy)
    terms = andy.get("/terms").json()
    assert terms[0]["id"] == str(world.term_id) and terms[0]["is_current_registration"] is True

    listing = andy.get("/courses", params={"term_id": str(world.term_id), "search": world.db101.code}).json()
    assert [c["code"] for c in listing["courses"]] == [world.db101.code]
    one = andy.get(f"/courses/{world.db101.id}").json()
    assert one["code"] == world.db101.code and one["sections"]

    assert andy.get(f"/courses/{uuid.uuid4()}").json() == {"error": "course_not_found"}
    assert andy.get("/courses", params={"term_id": str(uuid.uuid4())}).json() == {"error": "term_not_found"}

    found = andy.get("/search", params={"q": "Databases"}).json()  # text match; Gemini is off in tests
    assert world.db101.code in [r["code"] for r in found["results"]]


def test_record_and_planning_happy_paths(world):
    andy = sign_in(world.andy)
    assert andy.get("/me/progress").status_code == 200
    assert andy.get("/me/audit").json()["requirements"] == []

    event = andy.post("/me/events", json={"title": "Practice", "day": "T", "start_time": "15:00",
                                          "end_time": "17:00", "category": "extracurricular", "fixed": True})
    assert event.status_code == 201
    event_id = event.json()["id"]
    moved = andy.put(f"/me/events/{event_id}", json={"title": "Practice", "day": "R", "start_time": "15:00",
                                                     "end_time": "17:00"})
    assert moved.json()["day"] == "R"
    assert andy.delete(f"/me/events/{event_id}").status_code == 204
    assert andy.delete(f"/me/events/{event_id}").json() == {"error": "event_not_found"}

    assert andy.get("/me/preferences").json()["updated_at"] is None  # defaults, never 404
    saved = andy.put("/me/preferences", json={"preferred_time": "morning", "min_credits": 12, "max_credits": 15})
    assert saved.json()["preferred_time"] == "morning"
    assert andy.put("/me/preferences", json={"min_credits": 16, "max_credits": 12}).json() == {
        "error": "invalid_credit_range"}
    assert andy.put("/me/settings", json={"appearance": "dark"}).json()["appearance"] == "dark"


def test_refresh_run_404(world):
    andy = sign_in(world.andy)
    assert andy.get(f"/data/refresh/{uuid.uuid4()}").json() == {"error": "refresh_run_not_found"}


# --- every route: one success call, and the 404 of every route that takes an id ---------------------
# Closes the AUDIT.md Phase 1 gap "happy path and 404 per endpoint": the tests above go deep on the
# main endpoints, and this one makes sure no route is left without a success case. A new route fails
# the last assert until it's added here (the /dev pages are covered in test_dev.py / test_dev_access.py).

DEV_ROUTES = {("GET", "/dev"), ("POST", "/dev/chat"), ("GET", "/dev/courses"), ("GET", "/dev/lab/sections"),
              ("POST", "/dev/lab/solve"), ("GET", "/dev/search"), ("GET", "/dev/stats"), ("GET", "/dev/tables"),
              ("GET", "/dev/tables/{name}")}


def sse_events(response) -> list[tuple[str, dict]]:
    import json

    events, kind = [], None
    for line in response.iter_lines():
        if line.startswith("event: "):
            kind = line[7:]
        elif line.startswith("data: "):
            events.append((kind, json.loads(line[6:])))
    return events


def test_every_route_has_a_success_case_and_its_404s(world, monkeypatch):
    from app import advisor, refresh, suggest as suggest_engine
    from app.config import get_settings
    from app.main import app
    from app.mysau import run as mysau_run
    from tests.test_api_contract import ROUTES

    # No Gemini, no mySAU browser, no scraping: each route still runs its real handler and SQL.
    def no_key():
        raise RuntimeError("no Gemini key in tests")

    monkeypatch.setattr(get_settings(), "gemini_model", "test-model")
    monkeypatch.setattr(get_settings(), "demo_mode", False)
    monkeypatch.setattr(advisor, "get_client", no_key)  # Flow answers its calm "can't reach my tools"
    monkeypatch.setattr(suggest_engine, "get_client", no_key)  # Auto-generate explains in code
    monkeypatch.setattr(mysau_run, "run_connect",
                        lambda student_id, kinds, run_ids, live=None, **kw: live and live.complete({"runs": {}}))
    real_refresh = refresh.start_public_refresh
    monkeypatch.setattr(refresh, "start_public_refresh",
                        lambda: real_refresh({"degree_maps": lambda: 0, "course_info": lambda: 0}, wait=True))

    hit: set[tuple[str, str]] = set()

    def call(client, method, route, path, status, **kwargs):
        response = client.request(method, path, **kwargs)
        assert response.status_code == status, (method, path, response.text)
        hit.add((method, route))
        return response

    def connect_finished():  # the fake connect's thread releases the one-at-a-time lock
        assert mysau_run._lock.acquire(timeout=5)
        mysau_run._lock.release()

    anyone, missing, term = TestClient(app), str(uuid.uuid4()), str(world.term_id)

    # Public pages and sign-in.
    call(anyone, "GET", "/", "/", 200)
    call(anyone, "GET", "/home", "/home", 307, follow_redirects=False)
    # The test database has no demo data, so other checks may say down; the database itself is up.
    health = call(anyone, "GET", "/health", "/health", 200).json()
    assert {c["name"]: c["ok"] for c in health["checks"]}["Database"] is True
    call(anyone, "POST", "/auth/login", "/auth/login", 200, json={"email": world.andy.email, "password": "x"})
    andy = sign_in(world.andy)

    # The student's own record.
    assert call(andy, "GET", "/me", "/me", 200).json()["name"] == "Test Andy"
    completed = call(andy, "GET", "/me/completed-courses", "/me/completed-courses", 200).json()
    assert [c["course_code"] for c in completed] == [world.alg.code]
    call(andy, "GET", "/me/progress", "/me/progress", 200)
    assert call(andy, "GET", "/me/audit", "/me/audit", 200).json()["requirements"] == []

    # Events, preferences, settings.
    assert call(andy, "GET", "/me/events", "/me/events", 200).json() == []
    event = call(andy, "POST", "/me/events", "/me/events", 201, json={
        "title": "Shift", "day": "M", "start_time": "08:00", "end_time": "09:00", "category": "work"}).json()
    edit = {"title": "Shift", "day": "T", "start_time": "08:00", "end_time": "09:00"}
    assert call(andy, "PUT", "/me/events/{event_id}", f"/me/events/{event['id']}", 200, json=edit).json()["day"] == "T"
    call(andy, "DELETE", "/me/events/{event_id}", f"/me/events/{event['id']}", 204)
    gone = {"error": "event_not_found"}
    assert call(andy, "PUT", "/me/events/{event_id}", f"/me/events/{missing}", 404, json=edit).json() == gone
    assert call(andy, "DELETE", "/me/events/{event_id}", f"/me/events/{missing}", 404).json() == gone
    assert call(andy, "GET", "/me/preferences", "/me/preferences", 200).json()["updated_at"] is None
    assert call(andy, "PUT", "/me/preferences", "/me/preferences", 200, json={"lunch": True}).json()["updated_at"]
    assert call(andy, "GET", "/me/settings", "/me/settings", 200).json()["appearance"] == "light"
    assert call(andy, "PUT", "/me/settings", "/me/settings", 200, json={"larger_text": True}).json()["larger_text"] is True

    # Catalog and search.
    assert call(andy, "GET", "/terms", "/terms", 200).json()[0]["id"] == term
    assert call(andy, "GET", "/courses", f"/courses?term_id={term}", 200).json()["total"] == 5
    assert call(andy, "GET", "/courses", f"/courses?term_id={missing}", 404).json() == {"error": "term_not_found"}
    assert call(andy, "GET", "/courses/{course_id}", f"/courses/{world.lab.id}", 200).json()["code"] == world.lab.code
    assert call(andy, "GET", "/courses/{course_id}", f"/courses/{missing}", 404).json() == {"error": "course_not_found"}
    call(andy, "GET", "/search", "/search?q=Networks", 200)

    # Schedules, from the check to the PDF.
    body = {"name": "Every route", "term_id": term, "section_ids": [str(world.s_db.id)], "source": "manual"}
    assert call(andy, "POST", "/schedules/check", "/schedules/check", 200, json=body).json()["conflicts"] == []
    plan = call(andy, "POST", "/schedules", "/schedules", 201, json=body).json()
    assert [s["id"] for s in call(andy, "GET", "/schedules", "/schedules", 200).json()] == [plan["id"]]
    call(andy, "GET", "/schedules/{schedule_id}", f"/schedules/{plan['id']}", 200)
    call(andy, "PUT", "/schedules/{schedule_id}", f"/schedules/{plan['id']}", 200, json={**body, "name": "Renamed"})
    pdf = andy.get(f"/schedules/{plan['id']}/pdf")
    hit.add(("GET", "/schedules/{schedule_id}/pdf"))
    if pdf.status_code == 503:  # no Chromium on this machine (setup.cmd installs it)
        assert pdf.json() == {"error": "pdf_unavailable"}
    else:
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    call(andy, "DELETE", "/schedules/{schedule_id}", f"/schedules/{plan['id']}", 204)
    for method, route, kwargs in [("GET", "/schedules/{schedule_id}", {}),
                                  ("PUT", "/schedules/{schedule_id}", {"json": body}),
                                  ("DELETE", "/schedules/{schedule_id}", {}),
                                  ("GET", "/schedules/{schedule_id}/pdf", {})]:
        response = call(andy, method, route, route.replace("{schedule_id}", plan["id"]), 404, **kwargs)
        assert response.json() == {"error": "schedule_not_found"}

    # AI: Auto-generate (no plan, so nothing to build, said in words) and Flow (Gemini unreachable).
    assert call(andy, "POST", "/ai/suggest", "/ai/suggest", 200, json={}).json()["explanation"]
    reply = call(andy, "POST", "/ai/advisor", "/ai/advisor", 200, json={"message": "Hi Flow"}).json()
    assert reply["degraded"] is True and reply["reply"]
    with andy.stream("POST", "/ai/advisor/stream", json={"message": "Hi again"}) as response:
        assert response.status_code == 200
        events = sse_events(response)
    hit.add(("POST", "/ai/advisor/stream"))
    assert events[-1][0] == "complete" and events[-1][1]["result"]["degraded"] is True

    # Connect mySAU (fake browser) and its live steps.
    started = call(andy, "POST", "/me/connect-mysau", "/me/connect-mysau", 202, json={"fetch": ["sections"]}).json()
    with andy.stream("GET", f"/me/connect-mysau/events/{started['task_id']}") as response:
        assert response.status_code == 200 and sse_events(response)[-1][0] == "complete"
    hit.add(("GET", "/me/connect-mysau/events/{task_id}"))
    route = "/me/connect-mysau/events/{task_id}"
    assert call(andy, "GET", route, f"/me/connect-mysau/events/{missing}", 404).json() == {"error": "connect_not_found"}
    connect_finished()
    started = call(anyone, "POST", "/connect/mysau", "/connect/mysau", 202,
                   json={"student_id": str(world.andy.id), "fetch": ["audit"]}).json()
    assert [r["kind"] for r in started["runs"]] == ["audit"]
    connect_finished()
    assert call(anyone, "POST", "/connect/mysau", "/connect/mysau", 404,
                json={"student_id": missing, "fetch": ["audit"]}).json() == {"error": "student_not_found"}

    # Public data refresh (fake scrapers) and its run rows.
    runs = call(anyone, "POST", "/data/refresh/public", "/data/refresh/public", 202).json()["runs"]
    row = call(anyone, "GET", "/data/refresh/{run_id}", f"/data/refresh/{runs[0]['id']}", 200).json()
    assert row["status"] == "ok"
    assert call(anyone, "GET", "/data/refresh/{run_id}", f"/data/refresh/{missing}", 404).json() == {
        "error": "refresh_run_not_found"}

    # Sign out last: the session is gone afterwards.
    call(andy, "POST", "/auth/logout", "/auth/logout", 204)
    assert andy.get("/me").json() == {"error": "not_authenticated"}

    every = {(method, path) for method, path, _ in ROUTES}
    assert every - DEV_ROUTES - hit == set(), "a route has no success test here"
    assert DEV_ROUTES <= every, "a /dev route was renamed: update DEV_ROUTES"
