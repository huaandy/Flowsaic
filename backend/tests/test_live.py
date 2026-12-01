"""The shared live-progress layer (Phase 3) and Flow streaming over it. Gemini is a scripted stream;
no database. Checks that every status line comes from a real step, text streams through the
output guardrails, retries are reported honestly, and Stop ends the turn."""

import json
import random
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from google.genai import types

from app import advisor, auth, guardrails, live
from app.advisor import run_flow
from tests.test_advisor import call_response, make_data


# --- a streaming fake Gemini ---------------------------------------------------------------------------

def text_chunks(*pieces):
    """One streamed response: each piece is a chunk of text."""
    return [types.GenerateContentResponse(candidates=[types.Candidate(
        content=types.Content(role="model", parts=[types.Part.from_text(text=piece)]))]) for piece in pieces]


def call_chunks(*calls):
    return [call_response(*calls)]


class FakeStreamModels:
    def __init__(self, responses, on_chunk=None):
        self.responses = list(responses)  # each item: a list of chunks
        self.requests = []
        self.on_chunk = on_chunk

    def generate_content_stream(self, model, contents, config):
        self.requests.append({"contents": list(contents), "config": config})
        for chunk in self.responses.pop(0):
            if self.on_chunk:
                self.on_chunk(chunk)
            yield chunk


class FakeStreamClient:
    def __init__(self, responses, on_chunk=None):
        self.models = FakeStreamModels(responses, on_chunk)


def live_turn(message, responses, data=None, on_chunk=None, present=None):
    task = live.LiveTask("flow")
    client = FakeStreamClient(responses, on_chunk)
    result = run_flow(data or make_data(), message, [], client=client, model="m", live=task, present=present)
    return result, task.snapshot(), task


def tokens_of(events):
    return "".join(e["text"] for e in events if e["type"] == "token")


# --- LiveTask ---------------------------------------------------------------------------------------------

def test_events_are_typed_numbered_and_final():
    task = live.LiveTask("flow")
    task.step_started("a", "Searching the catalog…")
    task.step_done("a")
    task.retry(1, "Retry 1: fixing a conflict with ENGL 1013…")
    task.token("Hi")
    task.complete({"reply": "Hi"})
    task.token("late")  # nothing after the end
    events = task.snapshot()
    assert [e["type"] for e in events] == ["step_started", "step_done", "retry", "token", "complete"]
    assert [e["seq"] for e in events] == [1, 2, 3, 4, 5] and task.finished
    with pytest.raises(ValueError):
        live.LiveTask("flow").emit("progress_bar", pct=50)  # only the six real event types


def test_a_late_listener_gets_every_event_from_the_start():
    task = live.LiveTask("flow")
    task.step_started("a", "One")
    task.step_done("a")
    assert [e["seq"] for e in task.events_after(0, timeout=0)] == [1, 2]
    assert task.events_after(2, timeout=0.01) == []


def test_a_listener_wakes_as_soon_as_an_event_arrives():
    task = live.LiveTask("flow")
    threading.Timer(0.05, lambda: task.token("x")).start()
    started = time.monotonic()
    assert task.events_after(0, timeout=5)[0]["text"] == "x"
    assert time.monotonic() - started < 2


def test_start_turns_a_crash_or_a_silent_return_into_an_error():
    def crash(task):
        raise RuntimeError("secret student text")

    for work in (crash, lambda task: None):
        task = live.start(live.LiveTask("flow"), work)
        assert task.events_after(0, timeout=5)[-1] == {**task.snapshot()[-1], "type": "error", "code": "server_error"}


def test_a_cancelled_task_gets_no_error_added():
    task = live.LiveTask("flow")
    task.cancel()
    live.start(task, lambda t: None)
    time.sleep(0.1)
    assert task.snapshot() == [] and task.cancelled


def test_only_the_owner_can_find_a_task():
    me, someone = uuid.uuid4(), uuid.uuid4()
    task = live.start(live.LiveTask("mysau", owner=me), lambda t: t.complete({}))
    assert live.find(task.id, me) is task and live.find(task.id, someone) is None
    assert live.find("nope", me) is None


def test_sse_wire_format():
    event = {"type": "token", "seq": 7, "at": "t", "text": "Hi\nthere", "id": uuid.UUID(int=1)}
    wire = live.sse_format(event)
    assert wire.startswith("id: 7\nevent: token\ndata: ") and wire.endswith("\n\n")
    assert json.loads(wire.split("data: ", 1)[1]) == {"at": "t", "text": "Hi\nthere", "id": str(uuid.UUID(int=1))}


# --- StreamGuard ---------------------------------------------------------------------------------------------

REPLY = ("Hi {first_name}. Take CSCI 4203 Database Design and CSCI 4999 Fake Topics this spring.\n"
         "Quick replies: Add CSCI 4999 | Keep it")
SAFE = ("Hi Alex. Take CSCI 4203 Database Design and " + guardrails.UNKNOWN_COURSE + " Fake Topics this spring.\n")


def guard():
    return guardrails.StreamGuard(lambda codes: codes & {"CSCI 4203"}, set(), [], "Alex")


@pytest.mark.parametrize("seed", range(25))
def test_the_guard_never_shows_a_fake_code_a_raw_token_or_the_buttons_however_text_is_split(seed):
    rng = random.Random(seed)
    g, shown, i = guard(), "", 0
    while i < len(REPLY):
        step = rng.randint(1, 7)
        out = g.feed(REPLY[i:i + step])
        shown += out
        assert "CSCI 4999" not in shown and "{first" not in shown and "Quick" not in shown
        i += step
    shown += g.finish()
    assert shown.rstrip() == SAFE.rstrip()  # the newline before the buttons may or may not go out


def test_the_guard_stops_at_another_students_name():
    g = guardrails.StreamGuard(lambda codes: codes, set(), ["Jordan Brooks"], "Alex")
    shown = "".join(g.feed(w + " ") for w in "Your friend Jordan Brooks is taking CSCI 4203 too".split()) + g.finish()
    assert "Brooks" not in shown and g.stopped


def test_the_guard_looks_each_code_up_once():
    lookups = []
    g = guardrails.StreamGuard(lambda codes: lookups.append(set(codes)) or codes, set(), [], "Alex")
    for word in ("CSCI 4203 then CSCI 4203 again and again and again ".split()):
        g.feed(word + " ")
    g.finish()
    assert lookups == [{"CSCI 4203"}]


# --- Flow over the live layer ----------------------------------------------------------------------------------

def test_status_lines_come_from_real_steps_then_text_streams():
    result, events, _ = live_turn("Where do I stand?", [
        call_chunks(("get_my_progress", {})),
        text_chunks("You have ", "about 56 hours ", "left, {first_name}.\n", "Quick replies: Plan next term | Thanks"),
    ])
    started = [e["label"] for e in events if e["type"] == "step_started"]
    assert started == ["Thinking it through…", "Reading your degree map…", "Putting it together…"]
    assert all(any(d["type"] == "step_done" and d["id"] == s["id"] for d in events)
               for s in events if s["type"] == "step_started")  # every line is closed by its step
    first_token = next(i for i, e in enumerate(events) if e["type"] == "token")
    assert all(e["type"] != "token" for e in events[:first_token])
    assert tokens_of(events).strip() == result["reply"] == "You have about 56 hours left, Alex."
    assert "Quick" not in tokens_of(events)


def test_a_schedule_draft_streams_a_skeleton_then_its_validated_card():
    good = {"name": "Plan", "explanation": "x", "sections": ["CSCI 4203-001", "MATH 3043-001"]}
    result, events, _ = live_turn("Build it", [call_chunks(("propose_schedule", good)), text_chunks("Here it is.")],
                                  present=lambda p: {"name": p["name"], "section_ids": [s.id for s in p["sections"]]})
    draft = next(e for e in events if e["type"] == "step_started" and e.get("kind") == "schedule")
    done = next(e for e in events if e["type"] == "step_done" and e["id"] == draft["id"])
    assert draft["label"] == "Checking for time conflicts…"
    assert done["ok"] is True and done["proposal"]["name"] == "Plan" and len(done["proposal"]["section_ids"]) == 2
    assert result["proposals"][0]["name"] == "Plan"


def test_retries_are_reported_honestly():
    clash = {"name": "Clash", "explanation": "x", "sections": ["CSCI 4203-001", "MATH 3043-002"]}
    fixed = {"name": "Fixed", "explanation": "x", "sections": ["CSCI 4203-001", "MATH 3043-001"]}
    _, events, _ = live_turn("Build it", [call_chunks(("propose_schedule", clash)),
                                          call_chunks(("propose_schedule", fixed)), text_chunks("Fixed it.")])
    retries = [e for e in events if e["type"] == "retry"]
    assert [(e["n"], e["label"]) for e in retries] == [(1, "Retry 1: fixing a conflict with CSCI 4203…")]
    failed = [e for e in events if e["type"] == "step_done" and e["ok"] is False]
    assert len(failed) == 1 and "proposal" not in failed[0]  # the hidden draft never filled a card


def test_an_unchecked_claim_resets_the_streamed_text():
    result, events, _ = live_turn("Can I take CSCI 4353?", [
        text_chunks("CSCI 4353 isn't offered this term, sorry about that."),
        call_chunks(("get_course", {"code": "CSCI 4353"})),
        text_chunks("CSCI 4353 Deep Learning is offered and open to you."),
    ])
    reset = next(i for i, e in enumerate(events) if e.get("reset"))
    assert events[reset]["label"] == "Double-checking the catalog…"
    assert tokens_of(events[reset:]).strip() == result["reply"]


def test_stop_ends_the_turn_and_keeps_what_was_shown():
    task_box = {}

    def stop_after_some_text(chunk):
        task = task_box["task"]
        if tokens_of(task.snapshot()):
            task.cancel()  # the student presses Stop once words are on the screen

    task = live.LiveTask("flow")
    task_box["task"] = task
    client = FakeStreamClient([text_chunks("Here is a long answer ", "that keeps going ", "and going ", "on and on.")],
                              on_chunk=stop_after_some_text)
    result = run_flow(make_data(), "Tell me everything", [], client=client, model="m", live=task)
    shown = tokens_of(task.snapshot())
    assert result["stopped"] is True and shown and result["reply"] == shown.strip()
    assert "on and on" not in shown
    assert not any(e["type"] == "complete" for e in task.snapshot())


def test_crisis_messages_answer_without_streaming_gemini():
    result, events, _ = live_turn("I want to kill myself", [])
    assert "988" in result["reply"] and not [e for e in events if e["type"] == "step_started"]


# --- the endpoint --------------------------------------------------------------------------------------------------

def read_sse(response) -> list[dict]:
    events, kind = [], None
    for line in response.iter_lines():
        if line.startswith("event: "):
            kind = line[7:]
        elif line.startswith("data: "):
            events.append({"type": kind, **json.loads(line[6:])})
    return events


@pytest.fixture
def signed_in():
    from app.main import app

    client = TestClient(app)
    token = auth.create_session(uuid.uuid4())
    client.cookies.set(auth.SESSION_COOKIE, token)
    yield client
    auth.end_session(token)


def test_stream_endpoint_sends_steps_tokens_and_the_final_reply(signed_in, monkeypatch):
    def fake_advise(student_id, message, history, *, live, present):
        live.step_started("record", "Reading your degree map…")
        live.step_done("record")
        live.token("Hello there.")
        return advisor._turn_result("Hello there.", ["Plan my spring"], "Alex", prompt_version="v2")

    monkeypatch.setattr(advisor, "advise", fake_advise)
    with signed_in.stream("POST", "/ai/advisor/stream", json={"message": "hi"}) as response:
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"].startswith("no-cache")
        events = read_sse(response)
    assert [e["type"] for e in events] == ["step_started", "step_done", "token", "complete"]
    final = events[-1]["result"]
    assert final["reply"] == "Hello there." and final["suggestions"] == ["Plan my spring"]
    assert final["prompt_version"] == "v2" and final["proposals"] == []


@pytest.mark.parametrize(("raised", "code"), [(advisor.AdvisorUnavailable("gemini_model_not_set"), "gemini_model_not_set"),
                                               (LookupError("gone"), "not_authenticated"),
                                               (RuntimeError("boom"), "server_error")])
def test_stream_endpoint_errors_are_events_with_codes(signed_in, monkeypatch, raised, code):
    def fail(*args, **kwargs):
        raise raised

    monkeypatch.setattr(advisor, "advise", fail)
    with signed_in.stream("POST", "/ai/advisor/stream", json={"message": "hi"}) as response:
        events = read_sse(response)
    assert events[-1]["type"] == "error" and events[-1]["code"] == code


def test_stream_endpoint_rate_limit_is_a_plain_429(signed_in, monkeypatch):
    monkeypatch.setattr(guardrails, "flow_rate_limiter", guardrails.RateLimiter([(0, 60)]))
    response = signed_in.post("/ai/advisor/stream", json={"message": "hi"})
    assert response.status_code == 429 and response.json() == {"error": "rate_limited"}
