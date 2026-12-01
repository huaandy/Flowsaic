"""mySAU connect: open a real (headed) browser, let the student sign in, then export the
course schedule and the degree audit. Selectors come from a codegen recording (Nov 17).

Privacy (prompt 2), enforced here:
- A fresh browser context every run with no storage_state, no persistent profile, and
  downloads refused; the context and browser are closed in `finally`.
- No tracing, video or screenshots.
- The sign-in (Microsoft + Duo) is done by the student. Nothing here types into it.
- Files are captured from the network response body, in memory. The browser is shown a
  small "received" page instead, so the CSV and the audit PDF never touch the disk.
- Errors carry our own step name and the error type only, never page content or URLs.

The browser opens on the machine running the backend. Fine for the demo laptop; a hosting
problem for semester 2 (noted in AGENTS.md).
"""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlparse

log = logging.getLogger("flowsaic.mysau")

MYSAU_URL = "https://my.saumag.edu/ICS/"
MYSAU_HOST = "my.saumag.edu"
LOGIN_TIMEOUT_SECONDS = 300  # the student has 5 minutes to sign in
SIGNED_IN_CHECKS = 3  # signed in = the same signed-in mySAU page for this many 1 s checks
HOME_ATTEMPTS = 3
STEP_TIMEOUT_MS = 60_000
NAV_WAIT_MS = 30_000  # wait this long for a menu link before looking for it another way
RECALCULATE_TIMEOUT_MS = 120_000
CAPTURE_TIMEOUT_SECONDS = 90
EXPORT_ATTEMPTS = 2  # an export whose file never arrives is tried once more (see run_exports)
RECEIVED_PAGE = (
    "<!doctype html><title>Flowsaic</title><body style='font-family:sans-serif;padding:2em'>"
    # Shown where the export would have downloaded, sometimes the main window. It used to say "You
    # can close this tab", and closing it ended the whole connect (page_closed), so it says the opposite.
    "<p><strong>Flowsaic received this file.</strong></p>"
    "<p>Keep this window open. Flowsaic continues on its own and closes it when it's done.</p></body>"
)

# The loading screen shown over mySAU once the student is signed in, so they see one calm page
# instead of the browser clicking through mySAU on its own. It must never get in the exports' way:
# - pointer-events: none, so Playwright's clicks (and its hit-target check) reach mySAU underneath;
# - a closed shadow root and aria-hidden, so get_by_role / get_by_text never see its words;
# - styles set through the DOM and the spinner through element.animate, which mySAU's page rules
#   (Content-Security-Policy) allow, unlike <style> tags;
# - main window only, not mySAU's frames. It reads nothing from the page.
LOADING_SCRIPT = """(() => {
  if (window.top !== window) return;
  const text = __TEXT__;
  const key = Symbol.for('flowsaic.loading');
  const box = (words, style) => {
    const node = document.createElement('div');
    node.textContent = words || '';
    Object.assign(node.style, style);
    return node;
  };
  const mount = () => {
    if (window[key]) return;
    const root = document.documentElement;
    if (!root) {  // a brand-new page: cover it the moment <html> exists, before mySAU paints
      new MutationObserver((_, watch) => {
        if (document.documentElement) { watch.disconnect(); mount(); }
      }).observe(document, { childList: true });
      return;
    }
    const host = document.createElement('div');
    host.setAttribute('aria-hidden', 'true');
    Object.assign(host.style, { position: 'fixed', inset: '0', zIndex: '2147483647', pointerEvents: 'none' });
    const shadow = host.attachShadow({ mode: 'closed' });
    const panel = box('', { position: 'absolute', inset: '0', background: '#f6f7fb', display: 'flex',
      flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: '16px', padding: '24px',
      textAlign: 'center', color: '#1f2937', fontFamily: 'system-ui, "Segoe UI", sans-serif' });
    const spinner = box('', { width: '40px', height: '40px', borderRadius: '50%', border: '4px solid #dbe1ee',
      borderTopColor: '#4f46e5', boxSizing: 'border-box' });
    if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      spinner.animate([{ transform: 'rotate(0deg)' }, { transform: 'rotate(360deg)' }], { duration: 900, iterations: Infinity });
    }
    panel.append(box('Flowsaic', { fontSize: '24px', fontWeight: '700' }), spinner,
      box(text.what, { fontSize: '17px', maxWidth: '560px' }),
      box(text.keep, { fontSize: '14px', color: '#4b5563', maxWidth: '460px' }));
    shadow.append(panel);
    root.append(host);
    window[key] = true;
  };
  mount();
})()"""


def loading_text(fetch: set[str]) -> dict[str, str]:
    """What the loading screen says, naming only what this connect fetches."""
    parts = [words for kind, words in (("sections", "the course schedule"), ("audit", "your degree audit"))
             if kind in fetch]
    return {"what": f"Getting {' and '.join(parts) or 'your data'} from mySAU…",
            "keep": "Keep this window open. It closes by itself when it's done."}


def bring_back(page) -> None:
    """Show `page` (the loading-screen tab) again. Cosmetic only: never fails an export."""
    try:
        page.bring_to_front()
    except Exception:
        pass


def keep_in_front(page) -> Callable:
    """A context 'page' handler: when an export opens a new tab, switch straight back to the
    loading-screen tab, and again each time that tab loads or navigates, since a tab can take the
    focus again later. Seen live Dec 1: the exports open two tabs (one opening as the PDF was being
    built), and Chromium showed them, blank, instead of the loading screen. capture_file also
    switches back while it waits. The files are captured from the network, which works the same
    in a background tab."""
    def watch(new_page) -> None:
        bring_back(page)
        for event in ("domcontentloaded", "load", "framenavigated"):
            try:
                new_page.on(event, lambda *_: bring_back(page))
            except Exception:
                pass
    return watch


def show_loading_screen(context, page, fetch: set[str]) -> None:
    """Cover every page this browser opens from now on (and the current one) with the loading
    screen, and keep that tab in front. Purely cosmetic: if it can't be shown, the connect goes on
    exactly as before."""
    script = LOADING_SCRIPT.replace("__TEXT__", json.dumps(loading_text(fetch)))
    try:
        context.add_init_script(script)
        context.on("page", keep_in_front(page))
        page.evaluate(script)
    except Exception as error:
        log.info("loading screen not shown (%s)", type(error).__name__)


# Playwright error messages quote the page (element HTML, URLs), so they are never stored.
# Only these fixed hints are, picked by matching the message here in memory.
_ERROR_HINTS = (
    ("strict mode violation", "more_than_one_match"),
    ("has been closed", "page_closed"),
    ("execution context was destroyed", "page_navigated"),
    ("element is not attached", "page_navigated"),
    ("element is not visible", "not_visible"),
    ("interrupted by another navigation", "navigation_interrupted"),
    ("frame was detached", "page_navigated"),
    ("download is starting", "download"),
    ("page crashed", "page_crashed"),
    ("net::", "network"),
)


def error_hint(error: BaseException) -> str | None:
    message = str(error).lower()
    return next((hint for needle, hint in _ERROR_HINTS if needle in message), None)


# Where page content can start in a Playwright message: a quote, a tag, a bracket, a URL.
_PAGE_CONTENT_STARTS = re.compile(r"""["'`<(\[{]|https?:|www\.""", re.IGNORECASE)
SUMMARY_MAX = 80


def playwright_summary(error: BaseException) -> str | None:
    """For a Playwright error no hint matches: the start of Playwright's own wording only.

    The first line is cut before anything that can quote the page (selector text, element
    HTML, URLs), and only letters, digits and plain punctuation are kept, e.g.
    "Locator.click: Element is outside of the viewport". Never for our own or other errors.
    """
    if not type(error).__module__.startswith("playwright"):
        return None
    first_line = str(error).splitlines()[0] if str(error) else ""
    text = _PAGE_CONTENT_STARTS.split(first_line, maxsplit=1)[0]
    text = re.sub(r"[^A-Za-z0-9 .:_-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" :.-")
    return text[:SUMMARY_MAX].rstrip() or None


class ConnectError(RuntimeError):
    """A step failed. The message is ours: a step name, the error type and a fixed hint.

    When no hint fits a Playwright error, the start of Playwright's own wording is kept
    instead (see playwright_summary), so a new kind of failure still says what happened.
    """

    def __init__(self, step: str, cause: BaseException | None = None) -> None:
        self.step = step
        detail = ""
        if cause is not None:
            hint = error_hint(cause) or playwright_summary(cause)
            detail = f" ({type(cause).__name__}{': ' + hint if hint else ''})"
        super().__init__(f"{step} failed{detail}")


@dataclass
class Captured:
    sections_csv: bytes | None = None
    audit_pdf: bytes | None = None
    errors: dict[str, str] = field(default_factory=dict)  # kind -> our error message


def is_wanted(kind: str, headers: dict[str, str]) -> bool:
    """Is this response the file we are waiting for? kind is 'csv' or 'pdf'."""
    content_type = headers.get("content-type", "").lower()
    disposition = headers.get("content-disposition", "").lower()
    if kind == "pdf":
        return "application/pdf" in content_type or ".pdf" in disposition
    return "text/csv" in content_type or ".csv" in disposition or (
        "attachment" in disposition and "excel" in content_type
    )


def capture_file(context, page, kind: str, click: Callable[[], None]) -> bytes:
    """Run `click` and return the body of the file response it triggers (in memory)."""
    captured: dict[str, bytes] = {}

    def handle(route) -> None:
        # A request still in flight when we stop intercepting (or whose popup tab closed) is
        # settled by Playwright itself; answering it then raises "Route is already handled",
        # and Playwright re-raises that on our *next* call, failing an unrelated step (the
        # audit's first click). So a request we can no longer answer is left alone.
        try:
            if route.request.resource_type not in ("document", "xhr", "fetch", "other") or captured:
                route.continue_()
                return
            response = route.fetch()
            if is_wanted(kind, {k.lower(): v for k, v in response.headers.items()}):
                captured["body"] = response.body()
                route.fulfill(status=200, content_type="text/html", body=RECEIVED_PAGE)
            else:
                route.fulfill(response=response)
        except Exception:
            try:
                route.continue_()  # never leave the page waiting on a request we dropped
            except Exception:
                pass  # already settled: nothing to do

    context.route("**/*", handle)
    try:
        click()
        deadline = time.monotonic() + CAPTURE_TIMEOUT_SECONDS
        while "body" not in captured and time.monotonic() < deadline:
            page.wait_for_timeout(500)
            if len(context.pages) > 1:
                bring_back(page)  # a tab the export opened mustn't hide the loading screen
    finally:
        # ignoreErrors: handlers still running for in-flight requests can't fail the next step.
        context.unroute_all(behavior="ignoreErrors")
    if "body" not in captured:
        raise ConnectError(f"{kind}_not_received")
    return captured["body"]


def _on_mysau(page) -> bool:
    return urlparse(page.url).hostname == MYSAU_HOST


def wait_for_login(page, timeout_seconds: int = LOGIN_TIMEOUT_SECONDS) -> None:
    """Handles: already signed in; Login signs in at once; Login goes to Microsoft + Duo.

    Signed in = back on my.saumag.edu, fully loaded, with the Login button gone (it becomes a
    profile tab), on the same page for SIGNED_IN_CHECKS checks in a row. Coming back from
    Microsoft, mySAU redirects a few more times; a page caught mid-redirect has no Login
    button yet either, and navigating away from it then gets interrupted.
    """
    login = page.get_by_role("button", name="Login", exact=True)
    if login.count() and login.first.is_visible():
        login.first.click()
    deadline = time.monotonic() + timeout_seconds
    steady, last_url = 0, None
    while time.monotonic() < deadline:
        try:
            if _on_mysau(page):
                page.wait_for_load_state("load", timeout=5_000)
                if login.count() == 0:
                    steady = steady + 1 if page.url == last_url else 1
                    last_url = page.url
                    if steady >= SIGNED_IN_CHECKS:
                        return
                else:
                    steady = 0
            else:
                steady = 0
        except Exception:
            steady = 0  # the page is navigating (to or from Microsoft); look again in a second
        page.wait_for_timeout(1_000)
    raise ConnectError("login_timeout")


Mark = Callable[[str], None]


def close_other_pages(context, page) -> None:
    """The exports open popup tabs; close them so the next step only sees the main page."""
    for other in list(context.pages):
        if other is not page:
            try:
                other.close()
            except Exception:
                pass


def go_home(page, attempts: int = HOME_ATTEMPTS) -> None:
    """Every export starts from the mySAU home page, where its selectors were recorded.

    A navigation mySAU starts by itself (a redirect after sign-in) interrupts ours, so wait
    for the page to settle and try again. If mySAU keeps redirecting us to another of its
    own pages, that page has the same top menu, so go on from there.
    """
    for attempt in range(1, attempts + 1):
        try:
            page.goto(MYSAU_URL)
            page.wait_for_load_state("load")
            return
        except Exception as error:
            if attempt == attempts:
                if error_hint(error) == "navigation_interrupted" and _on_mysau(page):
                    page.wait_for_load_state("load")
                    return
                raise
            page.wait_for_timeout(2_000)
            try:
                page.wait_for_load_state("load", timeout=10_000)
            except Exception:
                pass


def export_sections(context, page, mark: Mark = lambda _: None) -> bytes:
    try:
        mark("home")
        go_home(page)
        mark("course_schedule_link")
        page.get_by_role("link", name="Course Schedule").click()
        page.wait_for_load_state("domcontentloaded")
        mark("csv_capture")
        return capture_file(context, page, "csv", lambda: page.get_by_role("link", name="CSV").click())
    finally:
        close_other_pages(context, page)


def settle(page) -> None:
    """Wait for the page a click opened to finish loading (no-op if nothing navigated)."""
    try:
        page.wait_for_load_state("load")
    except Exception:
        pass


def _visible(where, role: str, name: str, exact: bool):
    return where.get_by_role(role, name=name, exact=exact).filter(visible=True).first


def _child_frames(page) -> list:
    return [frame for frame in page.frames if frame is not page.main_frame]


def _other_role(role: str) -> str:
    return "button" if role == "link" else "link"


def find_fallback(page, name: str, exact: bool, role: str):
    """The target wasn't a visible `role` on the page. Is it there as the other role, or in a
    frame? Returns (locator, which) for the first visible match, or None. Counts only."""
    other = _other_role(role)
    candidates = [(page, other, f"as_{other}")]
    for frame in _child_frames(page):
        candidates += [(frame, role, "in_frame"), (frame, other, f"in_frame_as_{other}")]
    for where, as_role, which in candidates:
        locator = _visible(where, as_role, name, exact)
        if locator.count():
            return locator, which
    return None


def missing_reason(page, name: str, exact: bool, role: str) -> str:
    """A fixed code saying why nothing could be clicked. Counts only, never page text."""
    places = [page, *_child_frames(page)]
    if any(where.get_by_role(role, name=name, exact=exact).count() for where in places):
        return f"{role}_hidden"  # on the page, but in a collapsed or hidden part
    if any(where.get_by_text(name, exact=exact).filter(visible=True).count() for where in places):
        return "text_not_clickable"  # the words are shown, but not as a link or button
    return f"{role}_not_found"


def _path(url: str) -> str:
    return urlparse(url or "").path.lower().rstrip("/")


def prefer_under_current_page(page, name: str, exact: bool, role: str):
    """Among the visible matches, the first whose link goes below the page we are on.

    Some accounts (student workers, staff) have a top-menu "Academics" tab next to "Student".
    It comes first on the page, so "click Student, then Academics" opened that general
    Academics page (classroom lookup, majors list) instead of the Academics page inside
    Student. The page URL and hrefs are only compared here in memory, never stored.
    Returns None when no match is below this page, so the caller keeps its first match.
    """
    here = _path(page.url)
    if not here:
        return None
    matches = page.get_by_role(role, name=name, exact=exact).filter(visible=True)
    for i in range(matches.count()):
        item = matches.nth(i)
        target = _path(item.get_attribute("href") or "")
        if target.startswith(here + "/"):
            return item
    return None


def click_nav(page, name: str, *, exact: bool = False, role: str = "link",
              under_current_page: bool = False) -> None:
    """Click a menu link (or button) and wait for its page.

    mySAU pages carry the same menu more than once (a desktop menu and a hidden mobile one,
    or the same link in two places), so click the first visible match. A click on a page
    that is still loading can fail on its own; let it settle and try once more.

    If no visible match shows up within NAV_WAIT_MS, try the same name as the other role
    (link/button) and inside frames, since one student's mySAU page can differ from the one
    the steps were recorded on. If nothing fits, fail with a fixed reason code
    (link_not_found, link_hidden, text_not_clickable) instead of a bare timeout.
    """
    link = _visible(page, role, name, exact)
    settle(page)
    try:
        link.wait_for(state="visible", timeout=NAV_WAIT_MS)
    except Exception as error:
        if type(error).__name__ != "TimeoutError":
            raise
        found = find_fallback(page, name, exact, role)
        if found is None:
            raise ConnectError(missing_reason(page, name, exact, role)) from None
        link, which = found
        log.info("mySAU: %r was not a visible %s; clicked it %s", name, role, which)
    else:
        if under_current_page:
            link = prefer_under_current_page(page, name, exact, role) or link
    try:
        link.click()
    except Exception as error:
        if type(error).__name__ == "TimeoutError":
            raise
        page.wait_for_timeout(2_000)
        settle(page)
        link.click()
    settle(page)


def export_audit(context, page, mark: Mark = lambda _: None) -> bytes:
    try:
        mark("home")
        go_home(page)
        mark("student_link")
        click_nav(page, "Student", exact=True)
        mark("academics_link")
        click_nav(page, "Academics", under_current_page=True)  # Student's own, not the top menu's
        mark("view_all_details_link")
        click_nav(page, "View All Details")
        mark("recalculate_button")
        click_nav(page, "Recalculate Student Progress", role="button")
        try:  # recalculation reloads the page; wait for it to settle
            page.wait_for_load_state("networkidle", timeout=RECALCULATE_TIMEOUT_MS)
        except Exception:
            pass
        mark("printable_link")
        printable = page.get_by_role("link", name=re.compile(r"^Printable Degree Audit"))
        printable.wait_for(timeout=RECALCULATE_TIMEOUT_MS)
        mark("pdf_capture")
        return capture_file(context, page, "pdf", lambda: printable.click())
    finally:
        close_other_pages(context, page)


# kind -> (step name, status line, export function, Captured field)
EXPORTS = {
    "sections": ("sections_export", "exporting the course schedule", export_sections, "sections_csv"),
    "audit": ("audit_export", "recalculating and downloading the degree audit", export_audit, "audit_pdf"),
}


def run_exports(context, page, fetch: set[str], status: Callable[[str], None], result: Captured,
                exports: dict = EXPORTS) -> None:
    """Run each requested export on its own: one that fails doesn't lose the others.

    A failure is stored in result.errors[kind] as e.g.
    "audit_export:academics_link failed (Error: more_than_one_match)". After each export a
    status line says how it went ("sections received" / "sections failed"), so the live
    progress (Phase 4) closes each step when it really ends.
    """
    for kind, (step, line, export, attr) in exports.items():
        if kind not in fetch:
            continue
        status(line)
        for attempt in range(1, EXPORT_ATTEMPTS + 1):
            where = {"sub": "start"}

            def mark(sub: str, where=where) -> None:
                where["sub"] = sub

            try:
                setattr(result, attr, export(context, page, mark))
                result.errors.pop(kind, None)
                break
            except ConnectError as error:  # one of ours, e.g. csv_not_received
                result.errors[kind] = f"{step}:{where['sub']} failed ({error.step})"
                # The click happened but mySAU never sent the file (seen live Dec 1 on the course
                # schedule; the same export worked minutes earlier). The student is still signed
                # in, so try that export once more before giving up. Anything else isn't retried.
                if not error.step.endswith("_not_received") or attempt == EXPORT_ATTEMPTS:
                    break
                status(f"{kind} retrying")
            except Exception as error:
                result.errors[kind] = str(ConnectError(f"{step}:{where['sub']}", error))
                break
        status(f"{kind} {'failed' if kind in result.errors else 'received'}")


# The Phase 4 flow (MYSAU_HEADLESS_SCRAPE=true): a small sign-in window that closes as soon as the
# student is signed in, then the exports in a headless browser. Only mySAU's own cookies cross
# over, in memory; Microsoft's and Duo's never leave the sign-in window.
# Desktop width on purpose: at 520 px mySAU switches to its phone layout and hides the Login button
# in a menu, so it couldn't be clicked for the student (live test, Dec 1). 1280 is the width the
# one-window flow used, where the click works.
SIGN_IN_WINDOW_ARGS = ["--window-size=1300,820"]
SIGN_IN_VIEWPORT = {"width": 1280, "height": 720}
HANDOFF_DOMAIN = "saumag.edu"


def mysau_cookies(cookies: list[dict]) -> list[dict]:
    """The cookies the headless browser needs: my.saumag.edu's session, nothing from Microsoft."""
    return [c for c in cookies if (c.get("domain") or "").lstrip(".").lower().endswith(HANDOFF_DOMAIN)]


def sign_in(playwright, status: Callable[[str], None]) -> list[dict]:
    """Open the small sign-in window, wait for the student, return mySAU's cookies and close the
    window (closed in `finally`, whatever happens). Nothing is written anywhere."""
    browser = playwright.chromium.launch(headless=False, args=SIGN_IN_WINDOW_ARGS)
    context, step = None, "open_browser"
    try:
        context = browser.new_context(accept_downloads=False, viewport=SIGN_IN_VIEWPORT)
        page = context.new_page()
        page.set_default_timeout(STEP_TIMEOUT_MS)
        step = "open_mysau"
        page.goto(MYSAU_URL)
        step = "login"
        status("waiting for the student to sign in")
        wait_for_login(page)
        return mysau_cookies(context.cookies())
    except ConnectError:
        raise
    except Exception as error:
        raise ConnectError(step, error) from None
    finally:
        if context is not None:
            context.close()
        browser.close()


def run_browser(fetch: set[str], status: Callable[[str], None] = lambda _: None,
                *, headless_scrape: bool | None = None) -> Captured:
    """Open the browser, wait for the student's sign-in, export what was asked for.

    A failure before the exports (browser, sign-in) raises ConnectError and fails every run.
    A failed export is recorded in result.errors under its kind; the others still run.
    MYSAU_HEADLESS_SCRAPE picks the flow: off (default) = one visible browser for everything,
    as tested live Nov 24; on = sign in in a small window, then export headless (Phase 4).
    """
    from app.config import get_settings

    if headless_scrape is None:
        headless_scrape = get_settings().mysau_headless_scrape
    return _run_sign_in_then_headless(fetch, status) if headless_scrape else _run_headed(fetch, status)


def _run_headed(fetch: set[str], status: Callable[[str], None]) -> Captured:
    """The Nov 17-24 flow: one visible browser for sign-in and exports."""
    from playwright.sync_api import sync_playwright

    result = Captured()
    step = "open_browser"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = None
        try:
            # Fresh context: no storage_state, no tracing, no video, downloads refused.
            context = browser.new_context(accept_downloads=False)
            page = context.new_page()
            page.set_default_timeout(STEP_TIMEOUT_MS)
            step = "open_mysau"
            page.goto(MYSAU_URL)
            step = "login"
            status("waiting for the student to sign in")
            wait_for_login(page)
            status("signed in")
            # From here on the student sees Flowsaic's loading screen, not mySAU being clicked.
            show_loading_screen(context, page, fetch)
            step = "export"
            run_exports(context, page, fetch, status, result)
        except ConnectError:
            raise
        except Exception as error:
            raise ConnectError(step, error) from None
        finally:
            if context is not None:
                context.close()
            browser.close()
    return result


def _run_sign_in_then_headless(fetch: set[str], status: Callable[[str], None]) -> Captured:
    """Phase 4: the sign-in window is gone before any export starts; the exports run headless
    on mySAU's session cookies, which are dropped from memory as soon as they're handed over."""
    from playwright.sync_api import sync_playwright

    result = Captured()
    with sync_playwright() as playwright:
        cookies = sign_in(playwright, status)
        status("signed in")
        browser = playwright.chromium.launch(headless=True)
        context, step = None, "headless_open"
        try:
            context = browser.new_context(accept_downloads=False)
            context.add_cookies(cookies)
            cookies = None  # handed over; ours is gone
            page = context.new_page()
            page.set_default_timeout(STEP_TIMEOUT_MS)
            go_home(page)
            login = page.get_by_role("button", name="Login", exact=True)
            if login.count() and login.first.is_visible():
                raise ConnectError("signed_out")  # mySAU didn't accept the handed-over session
            step = "export"
            run_exports(context, page, fetch, status, result)
        except ConnectError:
            raise
        except Exception as error:
            raise ConnectError(step, error) from None
        finally:
            cookies = None
            if context is not None:
                context.close()
            browser.close()
    return result
