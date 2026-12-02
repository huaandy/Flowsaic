"""Live progress: ONE event layer for every long-running task (Phase 3). Flow streams its reply
through it now, and Connect mySAU reports its steps through it in Phase 4.

A LiveTask is a thread-safe, append-only list of typed events. The work runs in a background
thread and calls step_started / step_done / retry / token / error / complete as each real step
happens; nothing here invents progress. Listeners read the events as Server-Sent Events
(sse_response), and a listener that joins late gets every event from the start (replay), so a
page that reconnects never misses a step.

Event types (the contract for every task):
  step_started {id, label, kind?, reset?}  a real step began ("Searching the catalog…")
  step_done    {id, ok, ...}               it finished (ok false = it failed but the task goes on)
  retry        {n, label}                  an honest retry ("Retry 1: fixing a conflict with ENGL 1013…")
  token        {text}                      a piece of streamed text (Flow's reply)
  error        {code}                      the task failed; code is a snake_case error code. Ends the task.
  complete     {result}                    the task finished; result is the final payload. Ends the task.

The browser stopping (closing the stream) cancels the task: work checks `task.cancelled`
between steps and stops early.
"""

import json
import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

import anyio
from fastapi import Request
from fastapi.responses import StreamingResponse

EVENT_TYPES = ("step_started", "step_done", "retry", "token", "error", "complete")
FINAL_TYPES = ("error", "complete")
KEEPALIVE_SECONDS = 10.0  # an SSE comment this often keeps proxies from closing a quiet stream
TASK_TTL_SECONDS = 15 * 60  # finished tasks are forgotten after this


class LiveTask:
    """The events of one long-running task, safe to write from one thread and read from others."""

    def __init__(self, kind: str, owner=None):
        self.id = secrets.token_urlsafe(12)
        self.kind = kind  # "flow", later "mysau"
        self.owner = owner  # the student it belongs to; only they may listen
        self.created = time.monotonic()
        self._events: list[dict] = []
        self._changed = threading.Condition()
        self._cancel = threading.Event()

    # --- writing (the work's thread) ---------------------------------------------------------------

    def emit(self, type_: str, **data) -> None:
        """Append one event. Nothing is accepted after error/complete."""
        if type_ not in EVENT_TYPES:
            raise ValueError(f"unknown event type {type_!r}")
        with self._changed:
            if self.finished:
                return
            self._events.append({"type": type_, "seq": len(self._events) + 1,
                                 "at": datetime.now(UTC).isoformat(timespec="milliseconds"), **data})
            self._changed.notify_all()

    def step_started(self, step_id: str, label: str, **extra) -> None:
        self.emit("step_started", id=step_id, label=label, **extra)

    def step_done(self, step_id: str, ok: bool = True, **extra) -> None:
        self.emit("step_done", id=step_id, ok=ok, **extra)

    def retry(self, n: int, label: str) -> None:
        self.emit("retry", n=n, label=label)

    def token(self, text: str) -> None:
        if text:
            self.emit("token", text=text)

    def error(self, code: str) -> None:
        self.emit("error", code=code)

    def complete(self, result) -> None:
        self.emit("complete", result=result)

    # --- state ----------------------------------------------------------------------------------------

    @property
    def finished(self) -> bool:
        return bool(self._events) and self._events[-1]["type"] in FINAL_TYPES

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        """The listener went away (Stop, closed tab): the work stops at its next check."""
        self._cancel.set()
        with self._changed:
            self._changed.notify_all()

    def events_after(self, seq: int, timeout: float) -> list[dict]:
        """Events with a sequence number above seq, waiting up to timeout seconds for one."""
        with self._changed:
            if len(self._events) <= seq and not self.finished and not self.cancelled:
                self._changed.wait(timeout)
            return list(self._events[seq:])

    def snapshot(self) -> list[dict]:
        with self._changed:
            return list(self._events)


# --- running work --------------------------------------------------------------------------------------

_tasks: dict[str, LiveTask] = {}
_tasks_lock = threading.Lock()


def start(task: LiveTask, work: Callable[[LiveTask], None]) -> LiveTask:
    """Run work(task) in a background thread. A crash becomes error {code: server_error}, and work
    that returns without finishing is closed for it, so a listener never waits forever."""

    def run() -> None:
        try:
            work(task)
        except Exception as error:  # logged by type only: the message could quote student data
            import logging

            logging.getLogger("flowsaic.live").error("%s task failed (%s)", task.kind, type(error).__name__)
            task.error("server_error")
        finally:
            if not task.finished and not task.cancelled:
                task.error("server_error")

    with _tasks_lock:
        _forget_old()
        _tasks[task.id] = task
    threading.Thread(target=run, name=f"live-{task.kind}", daemon=True).start()
    return task


def register(task: LiveTask) -> LiveTask:
    """Make a task findable by its owner when its work runs in a thread of its own (Connect mySAU)."""
    with _tasks_lock:
        _forget_old()
        _tasks[task.id] = task
    return task


def find(task_id: str, owner) -> LiveTask | None:
    """A task by id, only for its owner (anyone else gets None, like a missing one)."""
    with _tasks_lock:
        task = _tasks.get(task_id)
    return task if task is not None and task.owner == owner else None


def _forget_old() -> None:
    now = time.monotonic()
    for task_id in [i for i, t in _tasks.items() if now - t.created > TASK_TTL_SECONDS and (t.finished or t.cancelled)]:
        _tasks.pop(task_id, None)


# --- Server-Sent Events -----------------------------------------------------------------------------------

def sse_format(event: dict) -> str:
    """One event in SSE wire format. Data is one JSON line (UUIDs and dates as strings)."""
    payload = {k: v for k, v in event.items() if k not in ("type", "seq")}
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {json.dumps(payload, default=str)}\n\n"


async def _event_stream(request: Request, task: LiveTask, since: int, cancel_on_close: bool = True):
    """Yield the task's events as SSE until it finishes or the listener disconnects. With
    cancel_on_close, a listener leaving stops the work (Flow's Stop); without it the work goes on
    (Connect mySAU: the student may still be signing in when the modal closes)."""
    seq, quiet = since, 0.0
    try:
        while True:
            # Wait in a worker thread, at most 1 s at a time, so a disconnect is noticed quickly.
            events = await anyio.to_thread.run_sync(task.events_after, seq, 1.0, abandon_on_cancel=True)
            if await request.is_disconnected():
                if cancel_on_close:
                    task.cancel()
                return
            if not events:
                if task.cancelled:
                    return
                quiet += 1.0
                if quiet >= KEEPALIVE_SECONDS:
                    quiet = 0.0
                    yield ": keepalive\n\n"
                continue
            quiet = 0.0
            for event in events:
                yield sse_format(event)
                seq = event["seq"]
            if events[-1]["type"] in FINAL_TYPES:
                return
    finally:
        if cancel_on_close and not task.finished:
            task.cancel()  # the response ended early (Stop, closed tab): stop the work


def sse_response(request: Request, task: LiveTask, since: int = 0, cancel_on_close: bool = True) -> StreamingResponse:
    """The task's events as a text/event-stream response (replayed from `since`)."""
    return StreamingResponse(
        _event_stream(request, task, since, cancel_on_close), media_type="text/event-stream",
        # No caching or proxy buffering: each event must reach the page as it happens.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
