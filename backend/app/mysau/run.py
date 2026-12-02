"""Run a mySAU connect for one existing student: browser -> sections import -> audit save.

One connect at a time (one browser, one student signing in). Each requested kind
('sections', 'audit') gets its own refresh_runs row with the student's id.
Errors stored in refresh_runs are our own short codes and the error type only.
"""

import threading
import uuid
from collections.abc import Callable

from app.mysau.audit_store import StudentNotFound, save_audit, student_exists
from app.mysau.connect import Captured, ConnectError, run_browser
from app.mysau.sections_import import ExportNotUnderstood, import_export_bytes
from app.refresh import finish_run, start_run

KINDS = ("sections", "audit")
_lock = threading.Lock()


class ConnectAlreadyRunning(RuntimeError):
    pass


# --- live progress (Phase 4): the connect's real steps, on the same layer as Flow ------------------

# Status lines from the browser -> (step id, what the student sees). Each line is emitted by the
# code at the moment that step really starts or ends (connect.py, run_exports).
STEP_STARTS = {
    "waiting for the student to sign in": ("sign_in", "Waiting for you to sign in to mySAU…"),
    "exporting the course schedule": ("sections", "Fetching this term's course schedule…"),
    "recalculating and downloading the degree audit": ("audit", "Recalculating and reading your degree audit…"),
}
WHAT = {"sections": "this term's course schedule", "audit": "your degree audit"}


def connect_error_code(message: str) -> str:
    """Our short error text -> a code the page turns into a friendly sentence with a Retry button."""
    m = message.lower()
    if "login_timeout" in m:
        return "login_timeout"
    if "page_closed" in m or "has been closed" in m:
        return "window_closed"
    if "signed_out" in m:
        return "signed_out"
    if "network" in m or "net::" in m:
        return "network"
    if any(k in m for k in ("not_found", "hidden", "not_clickable", "more_than_one_match", "not_visible",
                            "not_received", "navigated", "columns", "not understood")):
        return "layout_changed"
    return "connect_failed"


class LiveSteps:
    """Turns the connect's status lines into live events. Without a task it does nothing."""

    def __init__(self, task, also: Callable[[str], None] = lambda _: None):
        self.task, self.also = task, also

    def status(self, line: str) -> None:
        self.also(line)
        if self.task is None:
            return
        if line == "signed in":
            self.task.step_done("sign_in", label="Signed in")
        elif line in STEP_STARTS:
            step_id, label = STEP_STARTS[line]
            self.task.step_started(step_id, label)
        elif line.endswith(" retrying"):
            kind = line.rsplit(" ", 1)[0]
            what = {"sections": "the course schedule", "audit": "the degree audit"}.get(kind, kind)
            self.retries = getattr(self, "retries", 0) + 1
            self.task.retry(self.retries, f"Retry {self.retries}: mySAU didn't send {what}; asking again…")
        elif line.endswith((" received", " failed")):
            kind, outcome = line.rsplit(" ", 1)
            self.task.step_done(kind, ok=outcome == "received")


class ExportFailed(RuntimeError):
    """The browser couldn't export this kind; the message is the connect step's own."""


def _safe_error(step: str, error: BaseException) -> str:
    if isinstance(error, ExportNotUnderstood):
        return f"{step}: {error}"  # our own message, about the file's columns
    return f"{step} failed ({type(error).__name__})"


def run_connect(
    student_id: uuid.UUID,
    fetch: list[str],
    run_ids: dict[str, uuid.UUID],
    *,
    browser: Callable[[set[str], Callable[[str], None]], Captured] = run_browser,
    status: Callable[[str], None] = lambda _: None,
    live=None,
) -> None:
    """Browser, then imports. With `live` (an app.live.LiveTask) every real step is reported, and
    the task ends with complete {runs: {kind: {ok, code}}} (partial results say what's missing)
    or error {code} when nothing could be fetched (sign-in timed out, window closed...)."""
    steps = LiveSteps(live, status)
    try:
        try:
            captured = browser(set(fetch), steps.status)
        except ConnectError as error:
            for run_id in run_ids.values():
                finish_run(run_id, ok=False, error=str(error))
            if live is not None:
                live.error(connect_error_code(str(error)))
            return
        except Exception as error:
            for run_id in run_ids.values():
                finish_run(run_id, ok=False, error=_safe_error("browser", error))
            if live is not None:
                live.error("connect_failed")
            return
        if live is not None:
            live.step_started("save", "Saving to Flowsaic…")
        outcome = _import(student_id, run_ids, captured, status)
        if live is not None:
            live.step_done("save", ok=any(r["ok"] for r in outcome.values()))
            live.complete({"runs": outcome})
    finally:
        if live is not None and not live.finished:
            live.error("connect_failed")  # never leave the page waiting


def _import(student_id, run_ids, captured: Captured, status) -> dict[str, dict]:
    """Import what was captured; returns {kind: {ok, code}} for the page."""
    outcome: dict[str, dict] = {}

    try:
        if "sections" in run_ids:
            try:
                if "sections" in captured.errors:
                    raise ExportFailed(captured.errors["sections"])
                if captured.sections_csv is None:
                    raise ConnectError("sections_not_received")
                result = import_export_bytes(captured.sections_csv)
                status(f"imported {len(result.parsed.sections)} sections")
                finish_run(run_ids["sections"], ok=True, rows_changed=len(result.parsed.sections))
                outcome["sections"] = {"ok": True, "code": None}
            except (ConnectError, ExportFailed) as error:
                finish_run(run_ids["sections"], ok=False, error=str(error))
                outcome["sections"] = {"ok": False, "code": connect_error_code(str(error))}
            except Exception as error:
                finish_run(run_ids["sections"], ok=False, error=_safe_error("sections_import", error))
                outcome["sections"] = {"ok": False, "code": "layout_changed"}

        if "audit" in run_ids:
            try:
                if "audit" in captured.errors:
                    raise ExportFailed(captured.errors["audit"])
                if captured.audit_pdf is None:
                    raise ConnectError("audit_not_received")
                from app.mysau.audit_parser import parse_audit_pdf

                parsed = parse_audit_pdf(captured.audit_pdf)
                rows = save_audit(student_id, parsed)
                status(f"saved the audit: {len(parsed.requirements)} requirements, {len(parsed.courses)} courses")
                finish_run(run_ids["audit"], ok=True, rows_changed=rows)
                outcome["audit"] = {"ok": True, "code": None}
            except (ConnectError, ExportFailed) as error:
                finish_run(run_ids["audit"], ok=False, error=str(error))
                outcome["audit"] = {"ok": False, "code": connect_error_code(str(error))}
            except Exception as error:
                finish_run(run_ids["audit"], ok=False, error=_safe_error("audit_save", error))
                outcome["audit"] = {"ok": False, "code": "layout_changed"}
    finally:
        captured.audit_pdf = None  # drop the PDF bytes as soon as we are done
        captured.sections_csv = None
    return outcome


class AuditNeedsStudent(ValueError):
    """The audit attaches to an existing student; only the course schedule can run without one."""


def start_connect(
    student_id: uuid.UUID | None, fetch: list[str], *, wait: bool = False, **kwargs
) -> dict[str, uuid.UUID]:
    """Check the student, then run the connect in a background thread (or wait for it).

    student_id may be None for a sections-only connect: a teammate loading this term's live
    course schedule onto their own laptop. The audit always needs an existing student.
    """
    if student_id is None:
        if "audit" in fetch:
            raise AuditNeedsStudent
    elif not student_exists(student_id):
        raise StudentNotFound
    if not _lock.acquire(blocking=False):
        raise ConnectAlreadyRunning
    try:
        kinds = [kind for kind in KINDS if kind in fetch]
        run_ids = {kind: start_run(kind, student_id) for kind in kinds}
    except BaseException:
        _lock.release()
        raise

    def target() -> None:
        try:
            run_connect(student_id, kinds, run_ids, **kwargs)
        finally:
            _lock.release()

    thread = threading.Thread(target=target, name="mysau-connect", daemon=True)
    thread.start()
    if wait:
        thread.join()
    return run_ids
