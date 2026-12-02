"""Gemini failure handling (AUDIT.md C1, C2, H1, L2): timeouts, no network, rate limits and
odd tool arguments must end in a friendly error or a fallback, never a hang or a raw 500.
Gemini is mocked; no database, no network."""

from types import SimpleNamespace

import httpx2
import pytest
from google.genai import errors

from app import advisor, embeddings, suggest
from app.advisor import AdvisorTools, AdvisorUnavailable, run_flow
from app.suggest import SuggestRequest
from tests.test_advisor import FakeClient, call_response, make_data, text_response
from tests.test_embeddings import FakeClient as FakeEmbedClient
from tests.test_embeddings import api_error


def fake_settings(**overrides):
    return SimpleNamespace(gemini_api_key="test-key", embedding_dim=768, embedding_model="gemini-embedding-2",
                           **overrides)


class Raising:
    """A Gemini client whose every call raises `error` (what the SDK does with no network)."""

    def __init__(self, error: BaseException):
        self.models = SimpleNamespace(generate_content=self._raise)
        self.error = error

    def _raise(self, **kwargs):
        raise self.error


NO_NETWORK = [httpx2.ConnectError("no route"), httpx2.ReadTimeout("slow"), TimeoutError()]


# --- C1: every web-request client has a timeout and a short backoff ---------------------------------

def test_request_client_has_a_30_second_timeout_and_short_retry(monkeypatch):
    monkeypatch.setattr(embeddings, "get_settings", fake_settings)
    options = embeddings.get_client()._api_client._http_options
    assert options.timeout == 30_000  # milliseconds; the SDK default is None (no timeout at all)
    assert options.retry_options.attempts == 3
    assert {429, 500, 503} <= set(options.retry_options.http_status_codes)


def test_script_client_has_a_long_timeout_and_no_sdk_retry(monkeypatch):
    monkeypatch.setattr(embeddings, "get_settings", fake_settings)
    options = embeddings.get_client(embeddings.SCRIPT_TIMEOUT_SECONDS, retry=False)._api_client._http_options
    assert options.timeout == 300_000 and options.retry_options is None


def test_gemini_errors_cover_network_failures():
    for error in [*NO_NETWORK, errors.APIError(503, {"error": {"message": "down"}})]:
        assert isinstance(error, embeddings.GEMINI_ERRORS)


# --- C2: no network -> ai_unavailable, not a 500 ------------------------------------------------------

@pytest.mark.parametrize("error", NO_NETWORK, ids=lambda e: type(e).__name__)
def test_flow_without_network_is_ai_unavailable(error):
    with pytest.raises(AdvisorUnavailable) as raised:
        run_flow(make_data(), "hi", [], client=Raising(error), model="m")
    assert raised.value.code == "ai_unavailable"


@pytest.mark.parametrize("error", NO_NETWORK, ids=lambda e: type(e).__name__)
def test_auto_generate_without_network_falls_back_to_the_template(error):
    data = make_data()
    result = suggest.suggest(data, SuggestRequest(), Raising(error), "m")
    assert result.sections and result.explanation  # built by code, explained by the template


def test_find_courses_without_network_is_a_tool_error_not_a_crash():
    data = make_data()

    def search(query, codes):
        raise httpx2.ConnectError("no route")

    data.search = search
    result = AdvisorTools(data).call("find_courses", {"query": "security"})
    assert "unavailable" in result["error"]


# --- C1: a whole message has a deadline ----------------------------------------------------------------

def test_flow_stops_calling_tools_after_the_deadline():
    clock = iter([0.0, 0.0, 61.0, 61.0, 61.0])  # start, step 1, then past the 60 s deadline
    client = FakeClient([call_response(("get_my_progress", {})), text_response("Here is what I found so far.")])
    result = run_flow(make_data(), "plan my degree", [], client=client, model="m", now=lambda: next(clock))
    assert result["reply"] == "Here is what I found so far."
    requests = client.models.requests
    assert len(requests) == 2
    assert requests[0]["config"].tools and not requests[1]["config"].tools  # the late call can't use tools


# --- H1: search inside a request never sleeps on a 429 --------------------------------------------------

def test_request_embedding_fails_fast_on_a_rate_limit(monkeypatch):
    monkeypatch.setattr(embeddings, "get_settings", fake_settings)
    slept = []
    client = FakeEmbedClient([api_error(429, "RESOURCE_EXHAUSTED")])
    with pytest.raises(errors.APIError):
        embeddings.embed_texts(client, ["q"], sleep=slept.append, log=lambda _: None, waits=())
    assert slept == [] and len(client.calls) == 1


def test_search_courses_passes_no_waits(monkeypatch):
    from app import course_search

    seen = {}

    def fake_embed(client, texts, **kwargs):
        seen.update(kwargs)
        raise api_error(429, "RESOURCE_EXHAUSTED")

    monkeypatch.setattr(course_search, "embed_texts", fake_embed)
    with pytest.raises(errors.APIError):
        course_search.search_courses(object(), "databases", None)
    assert seen["waits"] == ()


# --- L2: a malformed tool argument is a tool error -------------------------------------------------------

@pytest.mark.parametrize("lunch", ["noon", 12, ["11:30", "12:30"]])
def test_find_schedules_with_a_bad_lunch_is_a_tool_error(lunch):
    result = AdvisorTools(make_data()).call("find_schedules", {"must": ["CSCI 4203"], "lunch": lunch})
    assert "lunch must be an object" in result["error"]


def test_find_schedules_with_a_good_lunch_still_works():
    result = AdvisorTools(make_data()).call("find_schedules", {"must": ["CSCI 4203"],
                                                               "lunch": {"start": "11:30", "end": "12:30"}})
    assert "error" not in result and result["options"]


def test_advisor_module_has_no_bare_api_error_catch():
    """Guard against a regression to `except errors.APIError` alone in Flow."""
    source = advisor.__file__
    with open(source, encoding="utf-8") as handle:
        assert "except errors.APIError" not in handle.read()


# --- why Gemini failed (Nov 30: running out of prepaid credits looked like a generic outage) ------------

@pytest.mark.parametrize(("error", "reason"), [
    (errors.ClientError(402, {"error": {"code": 402, "status": "RESOURCE_EXHAUSTED",
                                        "message": "Your prepayment credits are depleted."}}), "out_of_credits"),
    (errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid."}}), "bad_key"),
    (errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Too many requests."}}), "rate_limited"),
    (errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded."}}), "quota"),
    (errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "overloaded"}}), "server_error"),
    (httpx2.ReadTimeout("slow"), "timeout"),
    (httpx2.ConnectError("no route"), "network"),
    (ValueError("something else"), "other"),
], ids=lambda v: v if isinstance(v, str) else type(v).__name__)
def test_each_gemini_failure_gets_a_reason_and_an_action(error, reason):
    assert embeddings.gemini_failure_reason(error) == reason
    assert embeddings.FAILURE_HELP[reason]


def test_flow_says_why_in_the_log_and_console_but_not_to_the_student(monkeypatch, caplog):
    out_of_credits = errors.ClientError(402, {"error": {"code": 402, "status": "RESOURCE_EXHAUSTED",
                                                        "message": "Your prepayment credits are depleted."}})
    data = make_data()
    monkeypatch.setattr(advisor, "get_settings", lambda: type("S", (), {"gemini_model": "m", "demo_mode": False})())
    monkeypatch.setattr(advisor, "get_client", lambda: Raising(out_of_credits))
    monkeypatch.setattr(advisor, "load_advisor_data", lambda sid, client: data)
    logged = []
    monkeypatch.setattr(advisor.guardrails, "log_event", lambda kind, **fields: logged.append(fields))
    advisor._last_console_warning.clear()
    result = advisor.advise(None, "hi", [])
    assert result["degraded"] is True and result["reply"] == advisor.DOWN_REPLY_LATER  # no "in a minute"
    assert "credit" not in result["reply"].lower()  # students never hear about billing
    assert {"rule": "gemini_unavailable", "reason": "out_of_credits"}.items() <= logged[-1].items()
    assert "out_of_credits" in caplog.text and "ai.studio/projects" in caplog.text


def test_the_console_warning_is_not_repeated_every_message(caplog):
    advisor._last_console_warning.clear()
    for _ in range(3):
        advisor.warn_operator("network")
    assert caplog.text.count("Flow can't reach Gemini (network)") == 1


def test_a_passing_outage_still_says_in_a_minute():
    advisor._last_console_warning.clear()
    assert advisor.unavailable_reply("Alex", "server_error")["reply"] == advisor.DOWN_REPLY
