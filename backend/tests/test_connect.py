"""mySAU connect: login detection, file capture rules, the run, and the endpoint.
No browser, no network and no database: all faked."""

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.mysau import audit_parser, connect, run
from app.mysau.audit_store import StudentNotFound
from app.mysau.connect import Captured, ConnectError, is_wanted, wait_for_login

client = TestClient(app)


# --- login --------------------------------------------------------------------------------

class FakeLogin:
    def __init__(self, page):
        self.page = page
        self.first = self

    def count(self):
        return 0 if self.page.signed_in else 1

    def is_visible(self):
        return not self.page.signed_in

    def click(self):
        self.page.clicks += 1
        self.page.url = self.page.after_click


class FakePage:
    """url changes as time passes, like a student signing in at Microsoft."""

    def __init__(self, signed_in=False, after_click="https://my.saumag.edu/ICS/", signs_in_after=0):
        self.signed_in = signed_in
        self.url = "https://my.saumag.edu/ICS/"
        self.after_click = after_click
        self.signs_in_after = signs_in_after
        self.clicks = 0
        self.waits = 0

    def get_by_role(self, role, name, exact=False):
        assert (role, name) == ("button", "Login")
        return FakeLogin(self)

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        self.waits += 1
        if self.waits >= self.signs_in_after:
            self.url, self.signed_in = "https://my.saumag.edu/ICS/", True


def test_already_signed_in():
    page = FakePage(signed_in=True)
    wait_for_login(page, timeout_seconds=1)
    assert page.clicks == 0


def test_login_signs_in_at_once():
    page = FakePage(signs_in_after=1)
    wait_for_login(page, timeout_seconds=5)
    assert page.clicks == 1


def test_login_through_microsoft_waits_for_the_student():
    page = FakePage(after_click="https://login.microsoftonline.com/x", signs_in_after=3)
    wait_for_login(page, timeout_seconds=10)
    assert page.signed_in and page.waits >= 3


def test_a_page_caught_mid_redirect_is_not_signed_in_yet():
    # Back from Microsoft, mySAU redirects again: the first page has no Login button but is
    # gone a second later. Signed in only once the same page has stayed for a few checks.
    page = FakePage(signed_in=True)
    urls = iter(["https://my.saumag.edu/ICS/sso?step=1", "https://my.saumag.edu/ICS/sso?step=2"])

    def wait(ms):
        page.waits += 1
        page.url = next(urls, "https://my.saumag.edu/ICS/")

    page.wait_for_timeout = wait
    page.url = "https://my.saumag.edu/ICS/sso?step=0"
    wait_for_login(page, timeout_seconds=10)
    assert page.url == "https://my.saumag.edu/ICS/"
    assert page.waits >= 2 + connect.SIGNED_IN_CHECKS - 1


def test_login_timeout(monkeypatch):
    page = FakePage(after_click="https://login.microsoftonline.com/x", signs_in_after=10**9)
    with pytest.raises(ConnectError, match="login_timeout"):
        wait_for_login(page, timeout_seconds=0)


# --- capture ------------------------------------------------------------------------------

def test_is_wanted():
    assert is_wanted("pdf", {"content-type": "application/pdf"})
    assert is_wanted("pdf", {"content-type": "application/octet-stream", "content-disposition": 'attachment; filename="a.pdf"'})
    assert not is_wanted("pdf", {"content-type": "text/html"})
    assert is_wanted("csv", {"content-type": "text/csv; charset=utf-8"})
    assert is_wanted("csv", {"content-disposition": "attachment; filename=CourseSchedule.csv"})
    assert not is_wanted("csv", {"content-type": "application/pdf"})


# --- run ----------------------------------------------------------------------------------

@pytest.fixture
def finished(monkeypatch):
    runs = {}
    monkeypatch.setattr(run, "finish_run", lambda run_id, **kw: runs.__setitem__(run_id, kw))
    return runs


def ids():
    return {"sections": uuid.uuid4(), "audit": uuid.uuid4()}


def test_run_imports_sections_and_saves_the_audit(monkeypatch, finished):
    student = uuid.uuid4()
    saved = {}
    monkeypatch.setattr(run, "import_export_bytes",
                        lambda data: SimpleNamespace(parsed=SimpleNamespace(sections=[1, 2, 3])))
    monkeypatch.setattr(audit_parser, "parse_audit_pdf",
                        lambda data: SimpleNamespace(requirements=[1], courses=[1, 2]))
    monkeypatch.setattr(run, "save_audit", lambda sid, parsed: saved.setdefault(sid, 3))
    captured = Captured(sections_csv=b"csv", audit_pdf=b"%PDF")
    run_ids = ids()
    run.run_connect(student, ["sections", "audit"], run_ids, browser=lambda fetch, status: captured)
    assert finished[run_ids["sections"]] == {"ok": True, "rows_changed": 3}
    assert finished[run_ids["audit"]] == {"ok": True, "rows_changed": 3}
    assert saved == {student: 3}
    assert captured.audit_pdf is None  # bytes dropped after use


def test_sections_only_connect_needs_no_student(monkeypatch, finished):
    # A teammate loading the live course schedule onto their own laptop: no Flowsaic student.
    started = []
    monkeypatch.setattr(run, "start_run", lambda kind, student_id=None: started.append((kind, student_id)) or uuid.uuid4())
    monkeypatch.setattr(run, "student_exists", lambda sid: pytest.fail("no student lookup without a student"))
    monkeypatch.setattr(run, "import_export_bytes",
                        lambda data: SimpleNamespace(parsed=SimpleNamespace(sections=[1, 2])))
    fetched = []

    def browser(fetch, status):
        fetched.append(set(fetch))
        return Captured(sections_csv=b"csv")

    run_ids = run.start_connect(None, ["sections"], wait=True, browser=browser)
    assert started == [("sections", None)] and fetched == [{"sections"}]
    assert finished[run_ids["sections"]] == {"ok": True, "rows_changed": 2}


def test_the_audit_always_needs_a_student():
    with pytest.raises(run.AuditNeedsStudent):
        run.start_connect(None, ["sections", "audit"])


def test_a_failed_login_fails_every_run(finished):
    def browser(fetch, status):
        raise ConnectError("login_timeout")

    run_ids = ids()
    run.run_connect(uuid.uuid4(), ["sections", "audit"], run_ids, browser=browser)
    assert {r["error"] for r in finished.values()} == {"login_timeout failed"}
    assert all(r["ok"] is False for r in finished.values())


def test_errors_never_carry_page_content(monkeypatch, finished):
    def boom(data):
        raise ValueError("<html>Name: Private Person, ID 123</html>")

    monkeypatch.setattr(audit_parser, "parse_audit_pdf", boom)
    run_ids = {"audit": uuid.uuid4()}
    run.run_connect(uuid.uuid4(), ["audit"], run_ids, browser=lambda f, s: Captured(audit_pdf=b"%PDF"))
    assert finished[run_ids["audit"]]["error"] == "audit_save failed (ValueError)"


def test_a_missing_file_is_reported(finished):
    run_ids = {"sections": uuid.uuid4()}
    run.run_connect(uuid.uuid4(), ["sections"], run_ids, browser=lambda f, s: Captured())
    assert finished[run_ids["sections"]] == {"ok": False, "error": "sections_not_received failed"}


def test_browser_steps_wrap_unknown_errors():
    error = ConnectError("audit_export", TimeoutError("waiting for https://my.saumag.edu/?token=abc"))
    assert str(error) == "audit_export failed (TimeoutError)"


class Error(Exception):
    """Stands in for playwright's Error: its message quotes the page."""


def test_playwright_errors_get_a_fixed_hint_never_the_message():
    strict = Error('strict mode violation: get_by_role("link") resolved to 2 elements: <a href="/ICS/Student?id=123">Private Person</a>')
    assert str(ConnectError("audit_export:academics_link", strict)) == (
        "audit_export:academics_link failed (Error: more_than_one_match)")
    closed = Error("Target page, context or browser has been closed")
    assert str(ConnectError("x", closed)) == "x failed (Error: page_closed)"
    assert str(ConnectError("x", Error("<html>Name: Private Person</html>"))) == "x failed (Error)"


# --- exports ------------------------------------------------------------------------------

class FakeLocator:
    def __init__(self, page, role, name):
        self.page, self.role, self.name = page, role, name

    def filter(self, visible=None):
        assert visible is True  # menus repeat in hidden copies: only visible links
        return self

    @property
    def first(self):
        return self

    def click(self):
        self.page.clicked.append(self.name)
        if self.name == self.page.breaks_on and self.page.breaks > 0:
            self.page.breaks -= 1
            raise Error("strict mode violation: <a>Private Person, ID 123</a>")

    def wait_for(self, state=None, timeout=None):
        pass


class FakeMySAU:
    url = ""  # no page path: menu clicks keep their first visible match

    def __init__(self, breaks_on=None, breaks=99):
        self.breaks_on, self.breaks = breaks_on, breaks
        self.visited, self.clicked = [], []

    def goto(self, url):
        self.visited.append(url)

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass

    def get_by_role(self, role, name, exact=False):
        return FakeLocator(self, role, name if isinstance(name, str) else "Printable Degree Audit")


class FakeContext:
    def __init__(self, page):
        self.pages = [page]


class Redirecting:
    """A signed-in mySAU page that interrupts our first `fails` navigations with its own."""

    def __init__(self, fails, url="https://my.saumag.edu/ICS/"):
        self.fails, self.url, self.gotos = fails, url, 0

    def goto(self, url):
        self.gotos += 1
        if self.gotos <= self.fails:
            raise Error(f'Navigation to "{url}" is interrupted by another navigation to "{self.url}?token=abc"')
        self.url = url

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass


def test_going_home_waits_out_mysau_redirects():
    page = Redirecting(fails=2)
    connect.go_home(page)
    assert page.gotos == 3


def test_going_home_carries_on_from_another_mysau_page():
    page = Redirecting(fails=99, url="https://my.saumag.edu/ICS/Students/")
    connect.go_home(page)  # mySAU keeps sending us to one of its own pages: same top menu
    assert page.gotos == connect.HOME_ATTEMPTS


def test_going_home_gives_up_off_mysau():
    page = Redirecting(fails=99, url="https://login.microsoftonline.com/x")
    with pytest.raises(Error) as raised:
        connect.go_home(page)
    assert str(ConnectError("audit_export:home", raised.value)) == (
        "audit_export:home failed (Error: navigation_interrupted)")


def test_audit_starts_from_the_home_page_and_names_the_step_that_broke():
    page = FakeMySAU(breaks_on="Academics")
    result = Captured()
    connect.run_exports(FakeContext(page), page, {"audit"}, lambda _: None, result)
    assert page.visited == [connect.MYSAU_URL]  # back home first, wherever the last export left it
    assert page.clicked == ["Student", "Academics", "Academics"]  # one retry, then give up
    assert result.audit_pdf is None
    assert result.errors == {"audit": "audit_export:academics_link failed (Error: more_than_one_match)"}


def test_a_menu_click_that_fails_once_is_tried_again():
    page = FakeMySAU(breaks_on="Academics", breaks=1)
    connect.click_nav(page, "Academics")
    assert page.clicked == ["Academics", "Academics"]


def test_a_menu_click_that_times_out_is_not_retried():
    class TimingOut(FakeMySAU):
        def get_by_role(self, role, name, exact=False):
            locator = FakeLocator(self, role, name)

            def click():
                self.clicked.append(name)
                raise connect_timeout("Locator.click: Timeout 60000ms exceeded.")

            locator.click = click
            return locator

    from playwright.sync_api import TimeoutError as connect_timeout

    page = TimingOut()
    with pytest.raises(connect_timeout):
        connect.click_nav(page, "Academics")
    assert page.clicked == ["Academics"]  # a 60 s wait already happened; don't double it


# --- file capture -------------------------------------------------------------------------

class FakeRoute:
    """A request. settled=True: Playwright already answered it (we stopped intercepting
    while it was in flight, or its popup closed), so answering again fails."""

    def __init__(self, headers, settled=False, resource_type="document"):
        self.request = SimpleNamespace(resource_type=resource_type)
        self.headers, self.settled, self.answers = headers, settled, []

    def _answer(self, how):
        if self.settled:
            raise Error("Route.fulfill: Route is already handled!")
        self.answers.append(how)

    def fetch(self):
        return SimpleNamespace(headers=self.headers, body=lambda: b"csv bytes")

    def fulfill(self, **kwargs):
        self._answer("fulfill")

    def continue_(self):
        self._answer("continue")


class CaptureContext:
    def __init__(self, routes):
        self.routes, self.unrouted = routes, None

    def route(self, pattern, handler):
        self.handler = handler

    def unroute_all(self, behavior=None):
        self.unrouted = behavior


class CapturePage:
    def __init__(self, context):
        self.context = context

    def wait_for_timeout(self, ms):
        pass


def test_capture_survives_requests_playwright_already_settled():
    late = FakeRoute({"content-type": "text/html"}, settled=True)  # popup request, in flight at unroute
    csv = FakeRoute({"content-type": "text/csv"})
    context = CaptureContext([late, csv])

    def click():
        for route in context.routes:
            context.handler(route)  # must not raise: that error would fail the audit's next click

    body = connect.capture_file(context, CapturePage(context), "csv", click)
    assert body == b"csv bytes"
    assert csv.answers == ["fulfill"] and late.answers == []
    assert context.unrouted == "ignoreErrors"  # leftover handler errors are dropped, not re-raised


def test_a_dropped_request_is_let_through_instead_of_left_hanging(monkeypatch):
    monkeypatch.setattr(connect, "CAPTURE_TIMEOUT_SECONDS", 0)  # don't sit through the real 90 s wait

    class FetchFails(FakeRoute):
        def fetch(self):
            raise Error("Route.fetch: net::ERR_ABORTED")

    route = FetchFails({})
    context = CaptureContext([route])
    with pytest.raises(ConnectError, match="csv_not_received"):
        connect.capture_file(context, CapturePage(context), "csv", lambda: context.handler(route))
    assert route.answers == ["continue"]
    assert context.unrouted == "ignoreErrors"


# --- a menu item that isn't where it was recorded -----------------------------------------

class Item:
    def __init__(self, role, name, visible=True, href=None):
        self.role, self.name, self.visible, self.href = role, name, visible, href


class Found:
    """A locator over fake items: filter(visible=True), .first, count, wait_for, click."""

    def __init__(self, page, items):
        self.page, self.items = page, items

    def filter(self, visible=None):
        return Found(self.page, [i for i in self.items if i.visible == visible])

    @property
    def first(self):
        return Found(self.page, self.items[:1])

    def count(self):
        return len(self.items)

    def nth(self, i):
        return Found(self.page, self.items[i:i + 1])

    def get_attribute(self, name):
        assert name == "href"
        return self.items[0].href

    def wait_for(self, state=None, timeout=None):
        if not [i for i in self.items if i.visible]:
            from playwright.sync_api import TimeoutError as PlaywrightTimeout
            raise PlaywrightTimeout("Locator.wait_for: Timeout 30000ms exceeded.")

    def click(self):
        item = self.items[0]
        self.page.clicked.append((item.role, item.name, item.where) + ((item.href,) if item.href else ()))


class Frame:
    def __init__(self, page, items, where):
        self.page, self.items = page, items
        for item in items:
            item.where = where

    def _match(self, name, exact, wanted):
        return [i for i in self.items if wanted(i) and (i.name == name if exact else name.lower() in i.name.lower())]

    def get_by_role(self, role, name, exact=False):
        return Found(self.page, self._match(name, exact, lambda i: i.role == role))

    def get_by_text(self, text, exact=False):
        return Found(self.page, self._match(text, exact, lambda i: True))


class FakeAcademicsPage(Frame):
    """The Academics page as one student's mySAU might show it."""

    def __init__(self, items=(), framed=(), url="https://my.saumag.edu/ICS/"):
        self.clicked, self.url = [], url
        super().__init__(self, list(items), "page")
        self.main_frame = self
        self.frames = [self] + ([Frame(self, list(framed), "frame")] if framed else [])

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass


def test_a_visible_link_is_clicked_as_recorded():
    page = FakeAcademicsPage([Item("link", "View All Details")])
    connect.click_nav(page, "View All Details")
    assert page.clicked == [("link", "View All Details", "page")]


def test_a_button_with_the_links_name_is_clicked_instead():
    page = FakeAcademicsPage([Item("button", "View All Details")])
    connect.click_nav(page, "View All Details")
    assert page.clicked == [("button", "View All Details", "page")]


def test_a_link_inside_a_frame_is_clicked_there():
    page = FakeAcademicsPage(framed=[Item("link", "View All Details")])
    connect.click_nav(page, "View All Details")
    assert page.clicked == [("link", "View All Details", "frame")]


def test_the_recalculate_button_can_be_a_link():
    page = FakeAcademicsPage([Item("link", "Recalculate Student Progress")])
    connect.click_nav(page, "Recalculate Student Progress", role="button")
    assert page.clicked == [("link", "Recalculate Student Progress", "page")]


@pytest.mark.parametrize("items, framed, reason", [
    ([], [], "link_not_found"),
    ([Item("link", "Something Else")], [], "link_not_found"),
    ([Item("link", "View All Details", visible=False)], [], "link_hidden"),
    ([], [Item("link", "View All Details", visible=False)], "link_hidden"),
    ([Item("text", "View All Details")], [], "text_not_clickable"),
])
def test_nothing_to_click_gives_a_reason_code(items, framed, reason):
    page = FakeAcademicsPage(items, framed)
    with pytest.raises(ConnectError) as raised:
        connect.click_nav(page, "View All Details")
    assert raised.value.step == reason and page.clicked == []


TOP_MENU_ACADEMICS = Item("link", "Academics", href="/ICS/Academics/")  # student workers and staff have it


def test_academics_under_student_wins_over_the_top_menu_tab():
    student_academics = Item("link", "Academics", href="/ICS/Student/Academics.jnz")
    page = FakeAcademicsPage([TOP_MENU_ACADEMICS, Item("link", "Student", href="/ICS/Student/"),
                              student_academics], url="https://my.saumag.edu/ICS/Student/")
    connect.click_nav(page, "Academics", under_current_page=True)
    assert page.clicked == [("link", "Academics", "page", "/ICS/Student/Academics.jnz")]


def test_full_urls_and_case_still_match_the_page_we_are_on():
    page = FakeAcademicsPage([TOP_MENU_ACADEMICS,
                              Item("link", "Academics", href="https://my.saumag.edu/ics/student/Academics/")],
                             url="https://my.saumag.edu/ICS/Student/?tab=1")
    connect.click_nav(page, "Academics", under_current_page=True)
    assert page.clicked[0][3] == "https://my.saumag.edu/ics/student/Academics/"


def test_with_nothing_under_this_page_the_first_match_is_clicked_as_before():
    page = FakeAcademicsPage([TOP_MENU_ACADEMICS, Item("link", "Academics", href="/ICS/Other/")],
                             url="https://my.saumag.edu/ICS/Student/")
    connect.click_nav(page, "Academics", under_current_page=True)
    assert page.clicked == [("link", "Academics", "page", "/ICS/Academics/")]


def test_other_menu_clicks_keep_the_first_match():
    page = FakeAcademicsPage([TOP_MENU_ACADEMICS, Item("link", "Academics", href="/ICS/Student/Academics/")],
                             url="https://my.saumag.edu/ICS/Student/")
    connect.click_nav(page, "Academics")
    assert page.clicked[0][3] == "/ICS/Academics/"


def test_the_audit_error_names_the_reason_and_no_page_text():
    page = FakeAcademicsPage([Item("link", "Student"), Item("link", "Academics"),
                              Item("text", "Private Person, ID 123")])
    page.goto = lambda url: None
    result = Captured()
    connect.run_exports(FakeContext(page), page, {"audit"}, lambda _: None, result)
    assert result.errors == {"audit": "audit_export:view_all_details_link failed (link_not_found)"}


def test_unknown_playwright_errors_keep_only_playwrights_own_wording():
    from playwright.sync_api import Error as PlaywrightError

    cases = {
        "Locator.click: Element is outside of the viewport\nCall log:\n  - <a href='/ICS/x'>Private Person</a>":
            "x failed (Error: Locator.click: Element is outside of the viewport)",
        'Locator.click: Unexpected thing at get_by_role("link", name="Private Person, ID 123")':
            "x failed (Error: Locator.click: Unexpected thing at get_by_role)",
        "Page.goto: something odd at https://my.saumag.edu/ICS/?token=abc":
            "x failed (Error: Page.goto: something odd at)",
        "<html>Name: Private Person</html>": "x failed (Error)",
    }
    for message, stored in cases.items():
        assert str(ConnectError("x", PlaywrightError(message))) == stored
    assert len(str(ConnectError("x", PlaywrightError("Locator.click: " + "word " * 50)))) < 110
    # Errors that aren't Playwright's never get a summary.
    assert str(ConnectError("x", ValueError("Locator.click: Private Person"))) == "x failed (ValueError)"


def test_a_failed_audit_export_keeps_the_course_schedule():
    def broken_audit(context, page, mark):
        mark("printable_link")
        raise Error("Timeout waiting for <a>Printable Degree Audit for Private Person</a>")

    exports = {
        "sections": ("sections_export", "", lambda c, p, mark: b"csv", "sections_csv"),
        "audit": ("audit_export", "", broken_audit, "audit_pdf"),
    }
    result = Captured()
    connect.run_exports(None, None, {"sections", "audit"}, lambda _: None, result, exports=exports)
    assert result.sections_csv == b"csv"
    assert result.errors == {"audit": "audit_export:printable_link failed (Error)"}


def test_a_failed_course_schedule_export_still_runs_the_audit():
    def broken_sections(context, page, mark):
        mark("csv_capture")
        raise ConnectError("csv_not_received")

    exports = {
        "sections": ("sections_export", "", broken_sections, "sections_csv"),
        "audit": ("audit_export", "", lambda c, p, mark: b"%PDF", "audit_pdf"),
    }
    result = Captured()
    connect.run_exports(None, None, {"sections", "audit"}, lambda _: None, result, exports=exports)
    assert result.audit_pdf == b"%PDF"
    assert result.errors == {"sections": "sections_export:csv_capture failed (csv_not_received)"}


def test_each_kind_gets_its_own_result(monkeypatch, finished):
    monkeypatch.setattr(run, "import_export_bytes",
                        lambda data: SimpleNamespace(parsed=SimpleNamespace(sections=[1, 2, 3])))
    captured = Captured(sections_csv=b"csv",
                        errors={"audit": "audit_export:academics_link failed (Error: more_than_one_match)"})
    run_ids = ids()
    run.run_connect(uuid.uuid4(), ["sections", "audit"], run_ids, browser=lambda f, s: captured)
    assert finished[run_ids["sections"]] == {"ok": True, "rows_changed": 3}
    assert finished[run_ids["audit"]] == {
        "ok": False, "error": "audit_export:academics_link failed (Error: more_than_one_match)"}


# --- endpoint -----------------------------------------------------------------------------

def test_connect_endpoint(monkeypatch):
    student = uuid.uuid4()
    run_ids = ids()
    calls = []

    def start(student_id, fetch, **kwargs):
        calls.append((student_id, fetch))
        return run_ids

    monkeypatch.setattr(run, "start_connect", start)
    response = client.post("/connect/mysau", json={"student_id": str(student), "fetch": ["audit", "sections", "audit"]})
    assert response.status_code == 202
    assert calls == [(student, ["audit", "sections"])]
    assert {r["kind"] for r in response.json()["runs"]} == {"sections", "audit"}


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [(StudentNotFound(), 404, "student_not_found"), (run.ConnectAlreadyRunning(), 409, "connect_already_running")],
)
def test_connect_endpoint_errors(monkeypatch, error, status, code):
    def start(*args, **kwargs):
        raise error

    monkeypatch.setattr(run, "start_connect", start)
    response = client.post("/connect/mysau", json={"student_id": str(uuid.uuid4())})
    assert (response.status_code, response.json()) == (status, {"error": code})


def test_connect_endpoint_validates_input():
    assert client.post("/connect/mysau", json={"student_id": "x"}).json() == {"error": "invalid_request"}
    bad = client.post("/connect/mysau", json={"student_id": str(uuid.uuid4()), "fetch": ["grades"]})
    assert bad.status_code == 422
    empty = client.post("/connect/mysau", json={"student_id": str(uuid.uuid4()), "fetch": []})
    assert empty.status_code == 422


def test_connect_module_never_saves_session_state():
    source = open(connect.__file__, encoding="utf-8").read()
    for forbidden in ("storage_state(", "tracing.start", "record_video", "screenshot(", "launch_persistent_context", ".save_as("):
        assert forbidden not in source
