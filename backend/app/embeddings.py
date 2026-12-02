"""Gemini embeddings for RAG. Shared by the embed script, the search script and (later) AI suggest.

Two things are specific to gemini-embedding-2 (Google's embeddings docs, checked Nov 16):
- A plain list of strings in one request is combined into ONE embedding. To get one
  embedding per text, each text must be its own Content object.
- The task_type setting is not supported. The task goes in the text instead:
  documents as "title: ... | text: ...", queries as "task: search result | query: ...".
  Documents and queries must always use these same formats, or search quality drops.

Only course text and the search query are sent. Never student names, emails or IDs.
"""

import importlib
import time
from collections.abc import Callable, Sequence

from google import genai
from google.genai import errors, types

from app.config import get_settings
from app.models import EMBEDDING_DIM

RETRY_CODES = {429, 500, 502, 503, 504}  # rate limit or a temporary server problem
# Seconds to wait before each retry. The free tier allows roughly 100 texts a minute and
# sometimes needs several minutes to clear, so the later waits are long.
RETRY_WAITS = [15, 30, 60, 60, 60, 120, 120, 120]

# Web requests (Flow, search, Auto-generate) must never hang: one Gemini call gives up after this
# long (audit C1; the SDK's own default is no timeout at all). Scripts pass a longer one.
REQUEST_TIMEOUT_SECONDS = 30.0
SCRIPT_TIMEOUT_SECONDS = 300.0
# Short exponential backoff on 429/5xx for web requests: 1 s, then 2 s (with jitter), 3 tries in all.
# Long waits like RETRY_WAITS belong in scripts only (audit H1).
REQUEST_RETRY = types.HttpRetryOptions(attempts=3, initial_delay=1.0, max_delay=4.0, exp_base=2.0, jitter=0.5,
                                       http_status_codes=sorted(RETRY_CODES))


def _transport_errors() -> tuple[type[BaseException], ...]:
    """The HTTP library's base error. With no network the SDK raises httpx2.ConnectError or
    ReadTimeout, which are NOT errors.APIError (audit C2, checked Nov 30). google-genai 3.x uses
    httpx2; older releases used httpx, so both are caught when installed."""
    found: list[type[BaseException]] = [TimeoutError, ConnectionError]
    for module in ("httpx2", "httpx"):
        try:
            found.append(importlib.import_module(module).HTTPError)
        except (ImportError, AttributeError):
            continue
    return tuple(found)


# Everything a Gemini call can raise when Gemini is down, slow, rate-limited or unreachable.
GEMINI_ERRORS: tuple[type[BaseException], ...] = (errors.APIError, *_transport_errors())

# Why a Gemini call failed, and what whoever runs the laptop should do about it. Without this,
# running out of prepaid credits (402, Nov 30) looked like a generic outage in every log.
FAILURE_HELP = {
    "out_of_credits": "Gemini's prepaid credits are used up. Add credits at https://ai.studio/projects "
                      "(in the project this API key belongs to); Flow works again on the next message.",
    "no_key": "There's no GEMINI_API_KEY in .env. Add it (setup.cmd checks), then restart.",
    "bad_key": "Gemini refused the API key. Check GEMINI_API_KEY in .env, then restart.",
    "quota": "This key's Gemini quota is used up for now. Check the limits in AI Studio.",
    "rate_limited": "Gemini is rate-limiting this key (too many requests at once). It clears within a minute.",
    "server_error": "Gemini had a server error. It usually clears within a minute.",
    "timeout": "Gemini didn't answer within 30 seconds. Check the Wi-Fi; try again.",
    "network": "Can't connect to Gemini. Check the Wi-Fi.",
    "other": "Gemini returned an error. Try again; if it keeps happening, check AI Studio.",
}
# Reasons that waiting a minute won't fix: someone has to act first.
NEEDS_ACTION = {"out_of_credits", "no_key", "bad_key", "quota"}


def gemini_failure_reason(error: BaseException) -> str:
    """One of FAILURE_HELP's keys for a Gemini failure. Reads only the status code and Google's
    own message, never anything about the student."""
    if isinstance(error, errors.APIError):
        message = str(error.message or "").lower()
        if error.code == 402 or "prepayment" in message or "credits" in message or "billing" in message:
            return "out_of_credits"
        if error.code in (401, 403) or "api key" in message:
            return "bad_key"
        if error.code == 429:
            return "quota" if is_daily_quota(error) or "quota" in message else "rate_limited"
        if error.code and error.code >= 500:
            return "server_error"
        return "other"
    if isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower():
        return "timeout"
    if isinstance(error, GEMINI_ERRORS):
        return "network"
    return "other"


def chunk_content(code: str, title: str, description: str) -> str:
    """The chunk stored in doc_chunks.content: 'CSCI 3103 Data Structures: <description>'."""
    return f"{code} {title}: {description}"


def document_prompt(code: str, title: str, description: str) -> str:
    """The same chunk in the format gemini-embedding-2 expects for a document."""
    return f"title: {code} {title} | text: {description}"


def query_prompt(query: str) -> str:
    """A search query in the format gemini-embedding-2 expects for retrieval."""
    return f"task: search result | query: {query}"


def get_client(timeout_seconds: float | None = REQUEST_TIMEOUT_SECONDS, *, retry: bool = True) -> genai.Client:
    """A Gemini client. Defaults suit a web request (30 s per call, short backoff); scripts pass
    timeout_seconds=SCRIPT_TIMEOUT_SECONDS and retry=False because they do their own waiting."""
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set in backend/.env")
    if settings.embedding_dim != EMBEDDING_DIM:
        raise RuntimeError(
            f"EMBEDDING_DIM is {settings.embedding_dim} but doc_chunks.embedding is "
            f"vector({EMBEDDING_DIM}). Changing it needs a migration and a full re-embed."
        )
    options = types.HttpOptions(
        timeout=int(timeout_seconds * 1000) if timeout_seconds else None,  # the SDK takes milliseconds
        retry_options=REQUEST_RETRY if retry else None,
    )
    return genai.Client(api_key=settings.gemini_api_key, http_options=options)


def is_daily_quota(error: errors.APIError) -> bool:
    """True when a 429 is the per-day quota. Waiting a minute won't help, so don't retry.

    On the free tier gemini-embedding-2 allows 1,000 texts a day (each text counts as one).
    """
    details = error.details if isinstance(error.details, dict) else {}
    for item in details.get("error", {}).get("details", []):
        for violation in item.get("violations", []):
            if "PerDay" in violation.get("quotaId", ""):
                return True
    return False


def embed_texts(
    client: genai.Client,
    texts: list[str],
    *,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
    waits: Sequence[float] = RETRY_WAITS,
) -> list[list[float]]:
    """Embed each text separately in one request. Retries on rate limits and server errors,
    waiting `waits` seconds before each retry. Web requests pass waits=() so a 429 fails fast
    and the caller falls back to text search (audit H1); scripts keep the long waits."""
    settings = get_settings()
    contents = [types.Content(parts=[types.Part.from_text(text=text)]) for text in texts]
    config = types.EmbedContentConfig(output_dimensionality=EMBEDDING_DIM)

    for attempt in range(len(waits) + 1):
        try:
            response = client.models.embed_content(
                model=settings.embedding_model, contents=contents, config=config
            )
            break
        except errors.APIError as error:
            out_of_retries = attempt == len(waits)
            if error.code not in RETRY_CODES or out_of_retries or is_daily_quota(error):
                raise
            wait = waits[attempt]
            log(f"  Gemini returned {error.code} {error.status}; waiting {wait}s (retry {attempt + 1} of {len(waits)})")
            sleep(wait)

    vectors = [list(embedding.values) for embedding in response.embeddings or []]
    if len(vectors) != len(texts):
        raise RuntimeError(f"sent {len(texts)} texts but got {len(vectors)} embeddings back")
    for vector in vectors:
        if len(vector) != EMBEDDING_DIM:
            raise RuntimeError(f"expected {EMBEDDING_DIM} dimensions, got {len(vector)}")
    return vectors
