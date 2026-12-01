"""DEMO_MODE (Phase 5): no requests to SAU, no mySAU browser, and saved Flow answers for the
scripted demo prompts when Gemini can't be reached. No database, no network, no Gemini."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app import advisor, auth, demo_cache, demo_seed, refresh
from app.config import get_settings
from tests.test_advisor import make_data


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_mode", True)


@pytest.fixture
def signed_in():
    from app.main import app

    client = TestClient(app)
    token = auth.create_session(uuid.uuid4())
    client.cookies.set(auth.SESSION_COOKIE, token)
    yield client
    auth.end_session(token)


# --- no SAU, no browser -----------------------------------------------------------------------------

def test_demo_mode_never_starts_the_public_refresh(demo, monkeypatch):
    monkeypatch.setattr(get_settings(), "public_refresh_on_startup", True)
    monkeypatch.setattr(refresh, "public_refresh_due", lambda: pytest.fail("demo mode must not even check"))
    refresh.startup_refresh()


@pytest.mark.parametrize("path", ["/me/connect-mysau", "/connect/mysau"])
def test_demo_mode_connect_opens_no_browser_and_writes_nothing(demo, signed_in, monkeypatch, path):
    from app.mysau import run as mysau_run

    monkeypatch.setattr(mysau_run, "start_connect", lambda *a, **k: pytest.fail("no mySAU browser in demo mode"))
    body = {"student_id": str(uuid.uuid4())} if path == "/connect/mysau" else {}
    response = signed_in.post(path, json=body)
    assert response.status_code == 202
    assert {k: v for k, v in response.json().items() if k != "task_id"} == {"runs": [], "demo_mode": True}


def test_outside_demo_mode_connect_still_starts(signed_in, monkeypatch):
    from app.mysau import run as mysau_run

    run_id = uuid.uuid4()
    monkeypatch.setattr(mysau_run, "start_connect", lambda sid, fetch, **kwargs: {"sections": run_id})
    body = signed_in.post("/me/connect-mysau", json={}).json()
    assert body["runs"] == [{"id": str(run_id), "kind": "sections"}] and body["demo_mode"] is False
    assert body["task_id"]  # live progress for the modal (Phase 4)


# --- saved Flow answers ----------------------------------------------------------------------------------

CACHE = {"answers": [{
    "student_email": "alex@demo.flowsaic.test", "prompt": "Build me about 15 hours with no Friday classes",
    "prompt_version": "v2", "text": "Here's a draft, {first_name}.", "suggestions": ["Make it 12 credits"],
    "proposals": [{"name": "No Fridays", "explanation": "x", "sections": ["CSCI 4203-001", "MATH 3043-002"]},
                  {"name": "Gone", "explanation": "x", "sections": ["CSCI 9999-001"]}],
}]}


@pytest.fixture
def cache(monkeypatch):
    monkeypatch.setattr(demo_cache, "load", lambda path=None: CACHE)


def test_prompts_match_ignoring_case_spacing_and_punctuation(cache):
    assert demo_cache.lookup("alex@demo.flowsaic.test", "  build me about 15 HOURS with no friday classes!! ")
    assert demo_cache.lookup("alex@demo.flowsaic.test", "Build me 15 hours with no Friday classes") is None
    assert demo_cache.lookup("someone.else@demo.flowsaic.test", "Build me about 15 hours with no Friday classes") is None


def test_a_saved_answer_is_labelled_and_its_cards_are_checked_again(cache):
    data = make_data()
    result = demo_cache.cached_answer(data, "alex@demo.flowsaic.test", "Build me about 15 hours with no Friday classes", "v2")
    assert result["cached"] is True and result["degraded"] is True
    assert result["reply"] == "Here's a draft, Alex." and result["memory"].startswith("Here's a draft, {first_name}.")
    [card] = result["proposals"]  # the card whose section no longer exists was dropped
    assert card["name"] == "No Fridays"
    assert [c["code"] for c in card["conflicts"]] == ["time_overlap"]  # the checker ran on today's sections


def demo_advise(monkeypatch, *, demo_mode: bool, message: str):
    def down(*args, **kwargs):
        raise advisor.AdvisorUnavailable("ai_unavailable")

    data = make_data()
    data.student_email = "alex@demo.flowsaic.test"
    monkeypatch.setattr(advisor, "get_settings", lambda: type("S", (), {"gemini_model": "m", "demo_mode": demo_mode})())
    monkeypatch.setattr(advisor, "get_client", lambda: object())
    monkeypatch.setattr(advisor, "load_advisor_data", lambda sid, client: data)
    monkeypatch.setattr(advisor, "run_flow", down)
    return advisor.advise(uuid.uuid4(), message, [])


def test_gemini_down_in_demo_mode_uses_the_saved_answer(cache, monkeypatch):
    result = demo_advise(monkeypatch, demo_mode=True, message="Build me about 15 hours with no Friday classes")
    assert result["cached"] is True and result["proposals"]


def test_gemini_down_on_an_unscripted_prompt_is_the_calm_reply(cache, monkeypatch):
    result = demo_advise(monkeypatch, demo_mode=True, message="What's for lunch?")
    assert result["reply"] == advisor.DOWN_REPLY and not result.get("cached")


def test_outside_demo_mode_saved_answers_are_never_used(cache, monkeypatch):
    result = demo_advise(monkeypatch, demo_mode=False, message="Build me about 15 hours with no Friday classes")
    assert result["reply"] == advisor.DOWN_REPLY


def test_a_missing_or_broken_cache_file_means_no_saved_answers(tmp_path):
    demo_cache.load.cache_clear()
    assert demo_cache.load(tmp_path / "missing.json") == {"answers": []}
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert demo_cache.load(broken) == {"answers": []}
    demo_cache.load.cache_clear()


# --- the committed cache file ------------------------------------------------------------------------------

def test_the_committed_cache_covers_the_script_for_demo_user_1_only():
    demo_cache.load.cache_clear()
    data = json.loads(demo_cache.CACHE_PATH.read_text(encoding="utf-8"))
    prompts = [a["prompt"] for a in data["answers"]]
    assert sorted(prompts) == sorted(demo_cache.SCRIPTED_PROMPTS)
    assert {a["student_email"] for a in data["answers"]} == {demo_seed.ANDY.email}  # a made-up demo record


def test_the_committed_cache_holds_no_names_and_real_answers():
    data = json.loads(demo_cache.CACHE_PATH.read_text(encoding="utf-8"))
    for answer in data["answers"]:
        visible = answer["text"] + " ".join(answer["suggestions"])
        assert "Andy" not in visible and "Hua" not in visible and "@" not in visible
        assert "couldn't come up with an answer" not in answer["text"] and len(answer["text"]) > 200
        for card in answer["proposals"]:
            assert all(advisor.LABEL_RE.match(label) for label in card["sections"])


def test_the_starter_buttons_match_the_scripted_prompts():
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "AIAdvisor.tsx").read_text(encoding="utf-8")
    for prompt in demo_cache.SCRIPTED_PROMPTS[:4]:  # the four starters; the fifth is typed
        assert prompt in page, f"AIAdvisor.tsx STARTERS changed; re-record the cache: {prompt[:40]}"
