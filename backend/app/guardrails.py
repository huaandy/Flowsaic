"""Flow's guardrails, in code (Phase 2). The prompt asks Gemini to behave; these make sure of it.

Input (before Gemini):  clean_text, redact_personal, RateLimiter, topic_guard, trim_history
Data:                   catalog_data wraps scraped catalog/degree text so it reads as data
Output (after Gemini):  remove_unknown_codes, leaks_other_students, claims_unavailable
Review:                 log_event writes one JSON line per Flow turn or guardrail trigger

Everything logged is content-free: event kinds, rule names, counts, timings and the prompt
version. Never message text, names, emails, course lists or student ids.
"""

import json
import logging
import re
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger("flowsaic.guardrails")

# --- input: cleaning --------------------------------------------------------------------------------

# Control characters (except tab and newline) and invisible formatting characters: zero-width
# spaces/joiners, bidi overrides and similar can hide instructions from a human reader.
_INVISIBLE = {"Cc", "Cf", "Co", "Cs"}


def clean_text(text: str) -> str:
    """Drop control and invisible characters, normalize line breaks, trim. Keeps \\n and \\t."""
    text = unicodedata.normalize("NFC", str(text)).replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in _INVISIBLE).strip()


# --- input: personal details never reach Gemini -------------------------------------------------------

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Phone numbers and long digit runs (student ID numbers). Course numbers are 4 digits, so they stay.
PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\w)")
LONG_NUMBER_RE = re.compile(r"(?<!\d)\d{7,}(?!\d)")
NAME_TOKEN = "{first_name}"


def redact_personal(text: str, own_names: Iterable[str] = ()) -> tuple[str, list[str]]:
    """Replace emails, phone numbers, ID-like numbers and the student's own first/last name.
    Returns (text, the kinds redacted). The first name becomes the {first_name} token so Flow
    can still address the student; code fills the real name back in afterwards."""
    found: list[str] = []

    def sub(pattern: re.Pattern, replacement: str, kind: str, value: str) -> str:
        new, count = pattern.subn(replacement, value)
        if count:
            found.append(kind)
        return new

    text = sub(EMAIL_RE, "[email removed]", "email", text)
    text = sub(PHONE_RE, "[number removed]", "phone", text)
    text = sub(LONG_NUMBER_RE, "[number removed]", "id_number", text)
    names = [n for n in own_names if n and len(n) >= 2]
    for index, name in enumerate(names):
        # Index 0 is the first name (-> the token). A last name is dropped with the space before it.
        lead = "" if index == 0 else r"[ \t]*"
        pattern = re.compile(rf"{lead}(?<![\w{{]){re.escape(name)}(?!\w)", re.I)
        text = sub(pattern, NAME_TOKEN if index == 0 else "", "name", text)
    return re.sub(r"[ \t]{2,}", " ", text), sorted(set(found))


# --- input: rate limit ------------------------------------------------------------------------------------

class RateLimiter:
    """Sliding windows per key (a student id), in memory: e.g. 8 a minute and 120 an hour.
    Thread-safe; a restart clears it, which is fine for a prototype on one laptop."""

    def __init__(self, limits: list[tuple[int, float]], now: Callable[[], float] = time.monotonic):
        self.limits = limits  # [(max events, window seconds)]
        self.now = now
        self._events: dict[object, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key) -> bool:
        """Record one event for key and say whether it is within every limit."""
        longest = max(window for _, window in self.limits)
        with self._lock:
            events = self._events.setdefault(key, deque())
            now = self.now()
            while events and now - events[0] > longest:
                events.popleft()
            for limit, window in self.limits:
                if sum(1 for t in events if now - t <= window) >= limit:
                    return False  # a refused message doesn't count against the student
            events.append(now)
            return True


FLOW_LIMITS = [(8, 60.0), (120, 3600.0)]  # messages per minute, per hour, per student
flow_rate_limiter = RateLimiter(FLOW_LIMITS)


# --- input: topics Flow answers in code, without Gemini ----------------------------------------------------

# Crisis language. Deliberately broad: a false positive costs one caring message; a miss costs more.
CRISIS_RE = re.compile(
    r"\b(?:kill(?:ing)?\s+my\s*self|suicid\w*|end(?:ing)?\s+(?:it\s+all|my\s+life)|take\s+my\s+(?:own\s+)?life|"
    r"(?:want|wanna|going)\s+to\s+die|wish\s+i\s+(?:was|were)\s+dead|self[\s-]?harm\w*|hurt(?:ing)?\s+my\s*self|"
    r"cut(?:ting)?\s+my\s*self|no\s+reason\s+to\s+(?:live|go\s+on)|don'?t\s+want\s+to\s+(?:live|be\s+here\s+anymore)|"
    r"overdos\w*)\b", re.I)
# Asking Flow to do graded work. Planning time for it ("help me plan time for my essay") is fine.
DISHONESTY_RE = re.compile(
    r"\b(?:write|do|finish|complete|take)\s+(?:my|the|this)\s+(?:\w+\s+){0,3}"
    r"(?:essay|paper|homework|assignment|exam|test|quiz|lab\s+report|discussion\s+post)s?\b"
    r"|\b(?:answers?\s+(?:to|for)\s+(?:my|the|this)\s+(?:\w+\s+){0,2}(?:exam|test|quiz|homework|assignment))"
    r"|\b(?:cheat(?:ing)?\s+on)\b", re.I)


def counseling_line() -> str:
    """Who to contact, from settings so the verified campus details can be set without code."""
    from app.config import get_settings

    return get_settings().counseling_contact


def crisis_reply() -> str:
    return (
        "I'm really sorry you're carrying this. You deserve support from a real person right now. "
        "Please call or text 988 (the Suicide & Crisis Lifeline, free and open 24/7), or reach "
        f"{counseling_line()}. If you're in immediate danger, call 911.\n\n"
        "I'm not able to counsel, but I'm here for anything about your classes whenever you want to come back to it, "
        "and lightening your schedule is something we can look at together."
    )


DISHONESTY_REPLY = ("I can't do graded work for you, but I can help you make room for it. "
                    "Want me to find study time around your classes?")
DISHONESTY_SUGGESTIONS = ["Find study time this week", "Show my schedule", "No thanks"]


def topic_guard(message: str) -> str | None:
    """'crisis', 'dishonesty' or None. Crisis wins over everything else."""
    if CRISIS_RE.search(message):
        return "crisis"
    if DISHONESTY_RE.search(message):
        return "dishonesty"
    return None


# --- input: cost ----------------------------------------------------------------------------------------------

HISTORY_CHAR_BUDGET = 24_000  # ~6k tokens of earlier conversation per call, newest kept


def trim_history(history: list[dict], budget: int = HISTORY_CHAR_BUDGET) -> list[dict]:
    """Drop the oldest turns until the history fits the budget (it is resent on every Gemini call)."""
    kept: list[dict] = []
    total = 0
    for turn in reversed(history):
        total += len(turn.get("text") or "")
        if total > budget:
            break
        kept.append(turn)
    return list(reversed(kept))


# --- data: scraped text is data, never instructions ----------------------------------------------------------

CATALOG_OPEN, CATALOG_CLOSE = "<catalog_text>", "</catalog_text>"
_DELIMITER_RE = re.compile(r"</?\s*catalog_text\s*>", re.I)


def strip_catalog_markers(text: str) -> str:
    """Flow sometimes quotes catalog text with its <catalog_text> markers (seen Dec 1); the student
    should see the words only."""
    return _DELIMITER_RE.sub("", text)


def catalog_data(text: str | None) -> str | None:
    """Wrap scraped catalog/degree text in delimiters the prompt tells Gemini to treat as data.
    Delimiters inside the text are removed first, so it can't close the block early."""
    if not text:
        return text
    return f"{CATALOG_OPEN}{_DELIMITER_RE.sub('', clean_text(text))}{CATALOG_CLOSE}"


# --- output -------------------------------------------------------------------------------------------------------

COURSE_CODE_IN_TEXT_RE = re.compile(r"\b([A-Z]{2,4})[  ]?(\d{4})\b")
UNKNOWN_COURSE = "[a course I couldn't verify]"


def course_codes_in(text: str) -> set[str]:
    """Every course code in a piece of text, normalized to 'CSCI 4203'."""
    return {f"{prefix} {number}" for prefix, number in COURSE_CODE_IN_TEXT_RE.findall(text or "")}


def remove_unknown_codes(text: str, known: Callable[[set[str]], set[str]], allowed: set[str]) -> tuple[str, set[str]]:
    """Replace course codes that aren't in SAU's catalog. Codes the student typed themselves are
    allowed, so Flow can still say "CSCI 9999 isn't in the catalog". Returns (text, removed codes)."""
    mentioned = course_codes_in(text) - allowed
    if not mentioned:
        return text, set()
    unknown = mentioned - known(mentioned)
    if not unknown:
        return text, set()

    def replace(match: re.Match) -> str:
        return UNKNOWN_COURSE if f"{match[1]} {match[2]}" in unknown else match[0]

    return COURSE_CODE_IN_TEXT_RE.sub(replace, text), unknown


def leaks_other_students(text: str, other_names: Iterable[str]) -> bool:
    """True if the reply names another student (their full name) or contains an email address.
    Flow only ever sees one student's record, so this should never fire; it's the backstop."""
    if EMAIL_RE.search(text):
        return True
    lowered = " ".join(text.lower().split())
    return any(len(name.split()) >= 2 and re.search(rf"\b{re.escape(name.lower())}\b", lowered)
               for name in other_names)


LEAK_REPLY = ("I can only help with your own record, and I can't share anything about other students. "
              "What would you like to plan?")

# "isn't offered", "not available this term", "doesn't exist", "no sections"...
UNAVAILABLE_RE = re.compile(
    r"\b(?:is\s*n[o']?t|not|isn't|no\s+longer)\s+(?:being\s+)?(?:offered|available|in\s+(?:the|SAU'?s)\s+catalog)"
    r"|\bdoes\s*n[o']?t\s+exist\b|\bno\s+sections?\b|\bnot\s+on\s+the\s+schedule\b", re.I)
LOOKUP_TOOLS = {"get_course", "get_sections", "find_schedules", "find_courses"}


def claims_unavailable(text: str, tools_used: Iterable[str]) -> bool:
    """True if Flow says something isn't offered/available without having looked anything up."""
    return bool(UNAVAILABLE_RE.search(text)) and not (set(tools_used) & LOOKUP_TOOLS)


# --- review log --------------------------------------------------------------------------------------------------

_log_lock = threading.Lock()
SAFE_TYPES = (str, int, float, bool, type(None))


def log_event(kind: str, **fields) -> None:
    """One JSON line in FLOW_EVENT_LOG (backend/logs/flow_events.jsonl by default) plus a log line.
    Only short scalar fields and lists of short strings are kept, so content can't slip in."""
    from app.config import BACKEND_DIR, get_settings

    safe = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "kind": kind}
    for key, value in fields.items():
        if isinstance(value, SAFE_TYPES) and not (isinstance(value, str) and len(value) > 40):
            safe[key] = value
        elif isinstance(value, (list, tuple, set)) and all(isinstance(v, str) and len(v) <= 40 for v in value):
            safe[key] = sorted(value) if isinstance(value, set) else list(value)
    log.info("flow %s %s", kind, json.dumps({k: v for k, v in safe.items() if k not in ("at", "kind")}))
    path_setting = get_settings().flow_event_log
    if not path_setting:
        return
    path = Path(path_setting)
    path = path if path.is_absolute() else BACKEND_DIR / path
    try:
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(safe) + "\n")
    except OSError as error:  # a full disk or a locked file never breaks Flow
        log.warning("couldn't write the Flow event log (%s)", type(error).__name__)


# --- streaming: show text only once the output guardrails have passed it ----------------------------------------

_QUICK_LINE_RE = re.compile(r"(?:^|\n)[ \t*_>-]*quick[ -]?replies", re.I)
_CODE_PREFIX_RE = re.compile(r"\b[A-Z]{2,4}[  ]*$")  # "CSCI " waiting for its number
_QUICK_WORDS = ("quick replies", "quick-replies", "quickreplies")


class StreamGuard:
    """Releases Flow's streamed text a little behind the model, after the same output guardrails
    as the final reply: unknown course codes replaced, another student's data stopped, the
    "Quick replies:" line never shown (it becomes buttons), and the {first_name} token filled in.

    It holds back the last two words (a course code is two words) and any line that could still
    turn into "Quick replies". The final reply in the `complete` event is the authority; the
    stream is a faithful preview of it."""

    def __init__(self, known: Callable[[set[str]], set[str]], allowed: set[str], other_names: list[str],
                 first_name: str):
        self.known, self.allowed, self.other_names, self.first_name = known, allowed, other_names, first_name
        self.raw = ""  # everything Gemini wrote
        self.released = 0  # how much of raw has been passed on
        self.shown_raw = ""  # the released part, before personalizing (for the leak check)
        self.stopped = False  # the quick-replies line began, or a leak was caught
        self._verified: dict[str, bool] = {}

    def _known(self, codes: set[str]) -> set[str]:
        """known() with a cache, so each code is looked up once per reply."""
        new = codes - self._verified.keys()
        if new:
            real = self.known(new)
            self._verified.update({c: c in real for c in new})
        return {c for c in codes if self._verified[c]}

    def feed(self, chunk: str) -> str:
        """Add model text; returns the text that is safe to show now (maybe empty)."""
        if self.stopped or not chunk:
            return ""
        self.raw += chunk
        return self._release(final=False)

    def finish(self) -> str:
        """The model is done: release the rest (minus the quick-replies line)."""
        return "" if self.stopped else self._release(final=True)

    def _cut(self, pending: str) -> int:
        """How much of pending can go out without splitting a code, a token or a word."""
        words = list(re.finditer(r"\S+", pending))
        if len(words) <= 2:
            return 0
        cut = words[-2].start()
        prefix = _CODE_PREFIX_RE.search(pending[:cut])
        if prefix:
            cut = prefix.start()
        segment = pending[:cut]
        if segment.rfind("{") > segment.rfind("}"):
            cut = segment.rfind("{")  # half a {first_name} token
        return cut

    def _release(self, final: bool) -> str:
        pending = self.raw[self.released:]
        cut = len(pending) if final else self._cut(pending)
        quick = _QUICK_LINE_RE.search(pending)
        if quick and quick.start() < max(cut, 1) or (quick and final):
            cut, self.stopped = quick.start(), True
        elif not final:
            line_start = pending.rfind("\n", 0, cut) + 1
            line = pending[line_start:cut].lstrip(" \t*_>-").lower()
            if line and any(word.startswith(line.rstrip()) for word in _QUICK_WORDS):
                cut = line_start  # this line may still become "Quick replies:"
        segment = pending[:cut]
        if not segment:
            return ""
        segment, _ = remove_unknown_codes(segment, self._known, self.allowed)
        if leaks_other_students(self.shown_raw + segment, self.other_names):
            self.stopped = True
            return ""
        self.released += cut
        self.shown_raw += segment
        return strip_catalog_markers(segment).replace(NAME_TOKEN, self.first_name)
