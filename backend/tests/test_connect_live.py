"""Phase 4: Connect mySAU on the live-progress layer, and the sign-in-then-headless flow. No real
browser, no network, no database: the browser and the imports are faked."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app import auth, live
from app.mysau import connect, run
from app.mysau.connect import Captured, ConnectError


@pytest.fixture
def finished(monkeypatch):
    """refresh_runs rows are recorded in memory instead of the database."""
    rows = {}
    monkeypatch.setattr(run, "finish_run", lambda run_id, ok, error=None, rows_changed=None: rows.update({run_id: (ok, error)}))
    monkeypatch.setattr(run, "import_export_bytes",
                        lambda data: type("R", (), {"parsed": type("P", (), {"sections": [1, 2, 3]})()})())
    return rows


def fake_browser(captured=None, fail: str | None = None, exports=("sections", "audit")):
    """A browser that reports the real status lines in order, like connect.run_browser."""
    def browse(fetch, status):
        status("waiting for the student to sign in")
        if fail:
            raise ConnectError(fail)
        status("signed in")
        result = captured or Captured(sections_csv=b"csv")
        for kind, line in (("sections", "exporting the course schedule"),
                           ("audit", "recalculating and downloading the degree audit")):
            if kind in fetch and kind in exports:
                status(line)
                status(f"{kind} {'failed' if kind in result.errors else 'received'}")
        return result
    return browse


def events(task):
    return [(e["type"], e.get("id"), e.get("label"), e.get("ok")) for e in task.snapshot()]


def test_the_modal_sees_each_real_step_in_order(finished):
    task = live.LiveTask("mysau")
    ids = {"sections": uuid.uuid4()}
    run.run_connect(None, ["sections"], ids, browser=fake_browser(exports=("sections",)), live=task)
    assert [e[:2] for e in events(task)] == [
        ("step_started", "sign_in"), ("step_done", "sign_in"),
        ("step_started", "sections"), ("step_done", "sections"),
        ("step_started", "save"), ("step_done", "save"), ("complete", None)]
    assert task.snapshot()[-1]["result"] == {"runs": {"sections": {"ok": True, "code": None}}}
    assert ("step_done", "sign_in", "Signed in", True) in events(task)


@pytest.mark.parametrize(("failure", "code"), [
    ("login_timeout", "login_timeout"),
    ("open_mysau failed (Error: page_closed)", "window_closed"),
    ("signed_out", "signed_out"),
    ("open_mysau failed (Error: network)", "network"),
])
def test_a_failed_sign_in_is_an_error_code_the_page_can_explain(finished, failure, code):
    task = live.LiveTask("mysau")
    ids = {"sections": uuid.uuid4(), "audit": uuid.uuid4()}
    run.run_connect(uuid.uuid4(), ["sections", "audit"], ids, browser=fake_browser(fail=failure), live=task)
    assert task.snapshot()[-1]["type"] == "error" and task.snapshot()[-1]["code"] == code
    assert all(ok is False for ok, _ in finished.values())  # refresh_runs say failed too


def test_partial_data_saves_what_worked_and_says_what_is_missing(finished, monkeypatch):
    task = live.LiveTask("mysau")
    ids = {"sections": uuid.uuid4(), "audit": uuid.uuid4()}
    captured = Captured(sections_csv=b"csv", errors={"audit": "audit_export:academics_link failed (Error: link_not_found)"})
    run.run_connect(uuid.uuid4(), ["sections", "audit"], ids, browser=fake_browser(captured), live=task)
    assert task.snapshot()[-1]["result"]["runs"] == {
        "sections": {"ok": True, "code": None}, "audit": {"ok": False, "code": "layout_changed"}}
    assert ("step_done", "audit", None, False) in events(task)


def test_without_a_task_nothing_changes(finished):
    run.run_connect(None, ["sections"], {"sections": uuid.uuid4()}, browser=fake_browser(exports=("sections",)))
    assert list(finished.values()) == [(True, None)]


def test_a_crash_still_ends_the_task(monkeypatch):
    task = live.LiveTask("mysau")

    def boom(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(run, "finish_run", lambda *a, **k: None)
    monkeypatch.setattr(run, "_import", boom)
    with pytest.raises(RuntimeError):
        run.run_connect(None, ["sections"], {"sections": uuid.uuid4()}, browser=fake_browser(exports=("sections",)), live=task)
    assert task.snapshot()[-1] == {**task.snapshot()[-1], "type": "error", "code": "connect_failed"}


# --- the sign-in-then-headless flow ------------------------------------------------------------------

def test_only_mysaus_own_cookies_cross_to_the_headless_browser():
    cookies = [{"name": "ICS", "domain": "my.saumag.edu"}, {"name": "sau", "domain": ".saumag.edu"},
               {"name": "ESTSAUTH", "domain": "login.microsoftonline.com"}, {"name": "duo", "domain": ".duosecurity.com"}]
    assert [c["name"] for c in connect.mysau_cookies(cookies)] == ["ICS", "sau"]


def test_the_setting_picks_the_flow_and_defaults_to_the_tested_one(monkeypatch):
    calls = []
    monkeypatch.setattr(connect, "_run_headed", lambda fetch, status: calls.append("headed") or Captured())
    monkeypatch.setattr(connect, "_run_sign_in_then_headless", lambda fetch, status: calls.append("headless") or Captured())
    from app.config import get_settings

    assert get_settings().mysau_headless_scrape is False
    connect.run_browser({"sections"})
    monkeypatch.setattr(get_settings(), "mysau_headless_scrape", True)
    connect.run_browser({"sections"})
    assert calls == ["headed", "headless"]


def test_the_sign_in_window_is_wide_enough_for_mysaus_desktop_login_button():
    # Live test Dec 1: at 520 px mySAU's phone layout hid Login, so it wasn't clicked for the student.
    assert connect.SIGN_IN_VIEWPORT["width"] >= 1200


def test_the_new_flow_never_writes_or_keeps_a_session():
    source = open(connect.__file__, encoding="utf-8").read()
    body = source[source.index("def sign_in("):source.index("def run_browser(")] + \
        source[source.index("def _run_sign_in_then_headless("):]
    assert "context.cookies()" in body and "storage_state" not in body and "open(" not in body
    assert "cookies = None  # handed over" in body  # our copy is dropped right after the hand-over
    assert "headless=True" in body and "SIGN_IN_WINDOW_ARGS" in body


# --- the endpoints ---------------------------------------------------------------------------------------

@pytest.fixture
def client():
    from app.main import app

    c = TestClient(app)
    student = uuid.uuid4()
    token = auth.create_session(student)
    c.cookies.set(auth.SESSION_COOKIE, token)
    yield c, student
    auth.end_session(token)


def test_connect_returns_a_task_whose_events_only_its_owner_can_read(client, monkeypatch):
    c, student = client
    seen = {}

    def start(student_id, fetch, *, live=None):
        seen["task"] = live
        live.step_started("sign_in", "Waiting for you to sign in to mySAU…")
        live.complete({"runs": {"sections": {"ok": True, "code": None}}})
        return {"sections": uuid.uuid4()}

    monkeypatch.setattr(run, "start_connect", start)
    body = c.post("/me/connect-mysau", json={"fetch": ["sections"]}).json()
    assert body["task_id"] == seen["task"].id and seen["task"].owner == student
    with c.stream("GET", f"/me/connect-mysau/events/{body['task_id']}") as response:
        lines = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]
    assert lines[0]["label"] == "Waiting for you to sign in to mySAU…" and "result" in lines[-1]

    other = TestClient(c.app)
    token = auth.create_session(uuid.uuid4())
    other.cookies.set(auth.SESSION_COOKIE, token)
    assert other.get(f"/me/connect-mysau/events/{body['task_id']}").json() == {"error": "connect_not_found"}
    auth.end_session(token)


def test_closing_the_modal_does_not_stop_the_connect():
    task = live.LiveTask("mysau")
    assert "cancel_on_close=False" in open(__import__("app.routers.me", fromlist=["x"]).__file__, encoding="utf-8").read()
    assert not task.cancelled


# --- an export whose file never arrives is tried once more (live test, Dec 1) --------------------------

def test_an_export_whose_file_never_arrives_is_retried_once_and_can_succeed():
    calls, lines = [], []

    def flaky_sections(context, page, mark):
        calls.append(1)
        mark("csv_capture")
        if len(calls) == 1:
            raise ConnectError("csv_not_received")
        return b"csv"

    exports = {"sections": ("sections_export", "exporting the course schedule", flaky_sections, "sections_csv")}
    result = Captured()
    connect.run_exports(None, None, {"sections"}, lines.append, result, exports=exports)
    assert result.sections_csv == b"csv" and result.errors == {} and len(calls) == 2
    assert lines == ["exporting the course schedule", "sections retrying", "sections received"]


def test_a_second_missing_file_gives_up_and_other_failures_are_not_retried():
    calls = []

    def never(context, page, mark):
        calls.append(1)
        raise ConnectError("csv_not_received")

    def layout(context, page, mark):
        calls.append(2)
        raise ConnectError("link_not_found")

    result = Captured()
    connect.run_exports(None, None, {"sections", "audit"}, lambda _: None, result,
                        exports={"sections": ("sections_export", "", never, "sections_csv"),
                                 "audit": ("audit_export", "", layout, "audit_pdf")})
    assert calls == [1, 1, 2]  # two tries for the missing file, one for a page that changed
    assert set(result.errors) == {"sections", "audit"}


def test_the_retry_shows_as_an_honest_line_in_the_modal():
    task = live.LiveTask("mysau")
    steps = run.LiveSteps(task)
    steps.status("exporting the course schedule")
    steps.status("sections retrying")
    retry = [e for e in task.snapshot() if e["type"] == "retry"]
    assert [(e["n"], e["label"]) for e in retry] == [(1, "Retry 1: mySAU didn't send the course schedule; asking again…")]


# --- the loading screen over mySAU after sign-in (Dec 1) -----------------------------------------------

FAKE_HOME = """<!doctype html><html><body>
<nav><a href="/ICS/schedule" id="sched">Course Schedule</a> <a href="#" id="acad">Academics</a></nav>
<iframe srcdoc="<p>frame</p>"></iframe>
<script>document.getElementById('acad').onclick = e => { e.preventDefault(); document.title = 'clicked'; };</script>
</body></html>"""


@pytest.fixture
def chromium_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Exception:
            pytest.skip("Chromium is not installed (uv run playwright install chromium)")
        context = browser.new_context()
        # A fake mySAU on a fake host: nothing leaves the laptop.
        context.route("https://mysau.test/**", lambda route: route.fulfill(
            status=200, content_type="text/html",
            body=FAKE_HOME if route.request.url.endswith("/ICS/") else "<p id='next'>Schedule page</p>"))
        page = context.new_page()
        page.goto("https://mysau.test/ICS/")
        try:
            yield context, page
        finally:
            context.close()
            browser.close()


def covered(page) -> bool:
    return page.evaluate("[...document.documentElement.children].some(e => e.getAttribute('aria-hidden') === 'true'"
                         " && getComputedStyle(e).position === 'fixed')")


def test_the_loading_screen_covers_mysau_but_the_exports_still_click_through(chromium_page):
    context, page = chromium_page
    connect.show_loading_screen(context, page, {"sections", "audit"})
    assert covered(page)
    # Playwright's selectors never see the screen's words, and its clicks reach mySAU underneath.
    assert page.get_by_text("degree audit").count() == 0 and page.get_by_text("Flowsaic").count() == 0
    page.get_by_role("link", name="Academics").click(timeout=3_000)
    assert page.title() == "clicked"
    # mySAU's own frames aren't covered; the screen follows every page the export opens.
    assert not page.frames[1].evaluate("document.documentElement.children.length > 2")
    page.get_by_role("link", name="Course Schedule").click(timeout=3_000)
    page.wait_for_selector("#next")
    assert covered(page)
    popup = context.new_page()
    popup.goto("https://mysau.test/ICS/other")
    assert covered(popup)


def test_showing_it_twice_adds_one_screen(chromium_page):
    context, page = chromium_page
    connect.show_loading_screen(context, page, {"sections"})
    page.evaluate(connect.LOADING_SCRIPT.replace("__TEXT__", '{"what": "", "keep": ""}'))
    assert page.evaluate("[...document.documentElement.children].filter(e => e.getAttribute('aria-hidden') === 'true').length") == 1


def test_the_loading_screen_names_only_what_is_fetched():
    assert connect.loading_text({"sections", "audit"})["what"] == \
        "Getting the course schedule and your degree audit from mySAU…"
    assert connect.loading_text({"audit"})["what"] == "Getting your degree audit from mySAU…"
    assert "minute" not in connect.loading_text({"sections"})["keep"]  # Victor: no time promise


def test_a_screen_that_cant_be_shown_never_fails_the_connect():
    class Broken:
        def add_init_script(self, script):
            raise RuntimeError("page closed")

    connect.show_loading_screen(Broken(), None, {"sections"})  # no exception


def test_the_headed_flow_shows_it_right_after_sign_in():
    source = open(connect.__file__, encoding="utf-8").read()
    body = source[source.index("def _run_headed("):source.index("def _run_sign_in_then_headless(")]
    assert body.index('status("signed in")') < body.index("show_loading_screen(") < body.index("run_exports(")


def test_a_new_tab_from_an_export_sends_the_student_back_to_the_loading_screen():
    # Live, Dec 1: the audit's Printable Degree Audit link opened a new tab, and Chromium showed
    # it (blank while mySAU built the PDF) instead of the loading screen. Checked on the real
    # screen with a headed Chromium; Playwright reports every tab as visible, so here it's a fake.
    calls, handlers = [], {}

    class Page:
        def bring_to_front(self):
            calls.append("front")

        def evaluate(self, script):
            pass

    class Context:
        def add_init_script(self, script):
            pass

        def on(self, event, handler):
            handlers[event] = handler

    connect.show_loading_screen(Context(), Page(), {"audit"})
    handlers["page"](object())  # the export opens a tab
    assert calls == ["front"]


def test_switching_tabs_back_can_never_fail_an_export():
    class Closed:
        def bring_to_front(self):
            raise RuntimeError("Target page, context or browser has been closed")

    connect.keep_in_front(Closed())(object())  # no exception


def test_a_new_tab_that_loads_or_navigates_later_is_sent_back_again():
    # Live, Dec 1 (second run): the exports open two tabs, and a tab can take the focus after it
    # opens. Each later load or navigation of a new tab switches back to the loading screen too.
    fronted, listeners = [], {}

    class Main:
        def bring_to_front(self):
            fronted.append(1)

    class NewTab:
        def on(self, event, handler):
            listeners[event] = handler

    connect.keep_in_front(Main())(NewTab())
    assert len(fronted) == 1 and set(listeners) == {"domcontentloaded", "load", "framenavigated"}
    for handler in listeners.values():
        handler(object())
    assert len(fronted) == 4


def test_waiting_for_a_file_keeps_the_loading_screen_in_front(monkeypatch):
    # The belt to the braces above: while capture_file waits, any extra tab means switch back.
    fronted, waits = [], []

    class Context:
        pages = ["main", "pdf tab"]

        def route(self, pattern, handler):
            pass

        def unroute_all(self, behavior=None):
            pass

    class Main:
        def wait_for_timeout(self, ms):
            waits.append(ms)

        def bring_to_front(self):
            fronted.append(1)

    monkeypatch.setattr(connect, "CAPTURE_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(ConnectError, match="pdf_not_received"):
        connect.capture_file(Context(), Main(), "pdf", lambda: None)
    assert waits and len(fronted) == len(waits)
