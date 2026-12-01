"""Flow, Flowsaic's AI advisor (contract v2, Nov 17). Gemini behind it, with tools.

How Flow knows the student (their first name only; never last name, email or ID):
- A STUDENT RECORD in the system instructions: first name (Victor's decision, Nov 18; the
  first name only, and none for a placeholder account), program, classification, hours, passed and
  in-progress courses, every requirement's status, what they can take this term and what's
  blocked. Built from SQL by app/progress.py.
- Tools Gemini calls as needed (function calling, run here, scoped to this student):
  get_my_progress, get_course, find_courses (RAG), get_sections, check_schedule,
  find_schedules (the solver) and propose_schedule (a checked schedule card).
- The conversation so far, sent back by the front end (`memory` from earlier replies).

Rules: code does the exact work (eligibility, conflicts, combinations); Flow chooses, explains
and talks. Every proposed schedule goes through the checker. Flow never saves. Flow uses the
first name itself; a {first_name} it writes anyway (older memory did) is still filled in.
"""

import json
import re
import time as clock_time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import time

from google import genai
from google.genai import types
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select

from app import checker, guardrails, progress, prompts, solver
from app.checker import SectionInfo, StudentContext
from app.config import get_settings
from app.db import SessionLocal
from app.demo_seed import PLACEHOLDER_EMAILS, PLACEHOLDER_NAMES
from app.course_search import search_courses
from app.course_search import text_matches as course_text_matches
from app.embeddings import FAILURE_HELP, GEMINI_ERRORS, NEEDS_ACTION, gemini_failure_reason, get_client
from app.models import Course, Student, Term
from app.routers import planning
from app.guardrails import catalog_data
from app.normalize import COURSE_CODE_RE
from app.progress import missing_prereqs

MAX_STEPS = 10  # model calls per message (tool rounds + the final answer)
# Past this many seconds Flow stops calling tools and answers with what it has, so one message
# can't run on for minutes even when every call is slow (audit C1). Each call also times out at 30 s.
DEADLINE_SECONDS = 60.0
# How hard Gemini thinks on each chat call (None = the model's default). Low, measured Dec 1 on 13
# realistic turns run together: mean 66 s -> 42 s, worst 120 s -> 71 s, same answers (AUDIT.md).
CHAT_THINKING: str | None = "low"
WRAP_UP = ("(Flowsaic: two tool steps left. If you have a good schedule, call propose_schedule now; "
           "then answer the student.)")
ANSWER_NOW = "(Flowsaic: answer the student now in plain text, using what you already found.)"
MAX_PROPOSALS = 3
LABEL_RE = re.compile(r"^\s*([A-Z]+(?: [A-Z]+)* \d{4,5})\s*-\s*(\d{3}[A-Z]?)\s*$")
HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
NAME_TOKEN = "{first_name}"
UNKNOWN_NAME = "there"  # what {first_name} becomes while the account still has a placeholder name

# The system prompt lives in versioned files (backend/prompts/, app/prompts.py). FLOW_INSTRUCTIONS
# is the current default version, kept under its old name for the explain call in app/suggest.py.
FLOW_INSTRUCTIONS = prompts.load_prompt(prompts.DEFAULT_VERSION)
MAX_DRAFT_RETRIES = 2  # a schedule draft with conflicts is retried at most twice, then explained
# Per Gemini call, thinking included; a ceiling, not a target. 4,096 cut a 3-semester plan off
# mid-word (eval N04, Nov 30), because the model's thinking counts too. MESSAGE_TOKEN_BUDGET
# still bounds the cost of a whole message.
MAX_OUTPUT_TOKENS = 16_384
FINISH_IN_FULL = ("(Flowsaic: your last answer was cut off. Answer again completely, in under 180 words: "
                  "summarize instead of listing everything.)")
MESSAGE_TOKEN_BUDGET = 200_000  # per student message, across every call; past it Flow answers without tools

# --- tool declarations (what Gemini sees) ---------------------------------------------------

_SECTIONS_PARAM = {"type": "array", "items": {"type": "string"},
                   "description": "Section labels like 'CSCI 4203-001', from get_sections or find_schedules"}
_CODES_PARAM = {"type": "array", "items": {"type": "string"}, "description": "Course codes like 'CSCI 4203'"}

TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="get_my_progress",
        description="The student's full requirement tree: every group's status, hours, needed courses, "
                    "options and electives. Use for detailed degree-progress questions.",
        parameters_json_schema={"type": "object", "properties": {
            "group": {"type": "string", "description": "Optional: only the requirement group whose name contains this text"}}},
    ),
    types.FunctionDeclaration(
        name="get_course",
        description="One course: title, credits, description, prerequisites and whether the student meets "
                    "them, whether it's offered this term, and how it counts for the student. In prerequisites, "
                    "'A + B' means A and B are both needed (a lecture and its lab), as one option.",
        parameters_json_schema={"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
    ),
    types.FunctionDeclaration(
        name="find_courses",
        description="Search courses by meaning or name (e.g. 'security', 'Generative AI'). scope: 'can_take' "
                    "(default) = courses the student can take this term; 'offered' = any course offered this term; "
                    "'catalog' = every SAU course, offered or not (use it before saying a course doesn't exist).",
        parameters_json_schema={"type": "object", "properties": {
            "query": {"type": "string"},
            "scope": {"type": "string", "enum": ["can_take", "offered", "catalog"]},
            "only_can_take": {"type": "boolean", "description": "Older form of scope: false = 'offered'."}},
            "required": ["query"]},
    ),
    types.FunctionDeclaration(
        name="get_sections",
        description="This term's sections for up to 8 courses: label, days, times, instructor, open seats.",
        parameters_json_schema={"type": "object", "properties": {"codes": _CODES_PARAM}, "required": ["codes"]},
    ),
    types.FunctionDeclaration(
        name="check_schedule",
        description="Run the official checker on a set of sections: conflicts (time overlap, missing prereq, "
                    "duplicate course) and warnings (already passed, full, not on plan, over 18 credits).",
        parameters_json_schema={"type": "object", "properties": {"sections": _SECTIONS_PARAM}, "required": ["sections"]},
    ),
    types.FunctionDeclaration(
        name="find_schedules",
        description="Find section combinations with no time overlaps that meet the constraints. 'must' "
                    "courses are always included; 'optional' courses are added best first until the credits "
                    "reach min_credits. Returns up to 3 options, each already checked.",
        parameters_json_schema={"type": "object", "properties": {
            "must": _CODES_PARAM,
            "optional": _CODES_PARAM,
            "min_credits": {"type": "number"},
            "max_credits": {"type": "number", "description": "Default 18"},
            "unavailable": {"type": "array", "description": "Times the student can't do", "items": {
                "type": "object", "properties": {"days": {"type": "string", "description": "Letters MTWRFSU, R = Thursday"},
                                                 "start": {"type": "string", "description": "HH:MM 24-hour"},
                                                 "end": {"type": "string", "description": "HH:MM 24-hour"}},
                "required": ["days", "start", "end"]}},
            "days_off": {"type": "string", "description": "Days with no classes, letters MTWRFSU"},
            "earliest_start": {"type": "string", "description": "HH:MM"},
            "latest_end": {"type": "string", "description": "HH:MM"},
            "preferred_time": {"type": "string", "enum": ["morning", "midday", "afternoon", "evening"]},
            "preferred_days": {"type": "string", "description": "Days the student prefers, letters MTWRF (soft)"},
            "lunch": {"type": "object", "properties": {"start": {"type": "string"}, "end": {"type": "string"}}},
            "avoid_instructors": {"type": "array", "items": {"type": "string"}},
            "preferred_instructors": {"type": "array", "items": {"type": "string"}},
            "open_seats_only": {"type": "boolean"},
            "allow_online": {"type": "boolean", "description": "Default true"}}},
    ),
    types.FunctionDeclaration(
        name="propose_schedule",
        description="Show the student a schedule card (with a Save button) after running the checker. Returns "
                    "the checker's conflicts and warnings. Use for every schedule you recommend. Give option=N "
                    "to show option N of your last find_schedules result, or sections for any other schedule.",
        parameters_json_schema={"type": "object", "properties": {
            "name": {"type": "string", "description": "Short name, e.g. 'Spring 2027: afternoons, no Fridays'"},
            "option": {"type": "integer", "description": "An option number from the last find_schedules result"},
            "sections": _SECTIONS_PARAM,
            "explanation": {"type": "string", "description": "One or two sentences on why this schedule"},
            "as_requested": {"type": "boolean", "description": "true only when the student asked for these exact "
                             "sections: show it even with conflicts (no retries)"}},
            "required": ["name", "explanation"]},
    ),
]
TOOLS = types.Tool(function_declarations=TOOL_DECLARATIONS)


class AdvisorUnavailable(RuntimeError):
    """Gemini isn't configured or can't be reached. .code is the API error code; .reason says why
    (embeddings.FAILURE_HELP: out_of_credits, rate_limited, network...), for the logs."""

    def __init__(self, code: str, reason: str | None = None):
        super().__init__(code)
        self.code = code
        self.reason = reason


# --- the data Flow works from ----------------------------------------------------------------

@dataclass
class AdvisorData:
    first_name: str
    classification: str | None
    progress: dict
    context: StudentContext
    term_name: str | None
    load_sections: Callable[[list[str]], dict[str, list[SectionInfo]]]
    course_details: Callable[[str], dict | None]
    search: Callable[[str, list[str] | None], list[dict]]
    offered_codes: set[str] = field(default_factory=set)
    # (code, title) -> [{code, title}]: same subject, title starting the same way
    # ("Senior Project" -> "Senior Project I", "Senior Project II"), so a lookup shows the whole sequence.
    related_courses: Callable[[str, str], list[dict]] = lambda code, title: []
    # Saved scheduling preferences (GET /me/preferences shape); None = none loaded.
    preferences: dict | None = None
    # Output guardrails: which of these codes are real SAU courses, and other students' names
    # (only to make sure a reply never contains them). Never sent to Gemini.
    known_codes: Callable[[set[str]], set[str]] = lambda codes: set(codes)
    other_names: Callable[[], list[str]] = lambda: []
    # The student's own first and last name: removed from their messages before Gemini sees them.
    own_names: list[str] = field(default_factory=list)
    # Courses whose code or title matches the words (find_courses scope 'catalog'): [{code, title, description}]
    title_matches: Callable[[str], list[dict]] = lambda query: []
    # Which demo student this is, for saved demo answers (app/demo_cache.py). Never sent to Gemini.
    student_email: str = ""


def _hours(value) -> str:
    return "?" if value is None else f"{float(value):g}"


def build_student_record(data: AdvisorData) -> str:
    """Everything Flow should know up front, as plain text. No name, email or ID (Phase 2): where
    Flow would use the first name it writes the {first_name} token, filled in by code afterwards."""
    p = data.progress
    lines = ["STUDENT RECORD (from SAU's data; no name, email or ID number is included)"]
    lines.append(f"Name: not included; write {NAME_TOKEN} where you'd use their first name"
                 if data.first_name != UNKNOWN_NAME else "Name: not known yet (don't use a name)")
    lines.append(f"Planning term: {data.term_name or 'unknown'}")
    if p["source"] == "audit":
        lines.append("Program: from the student's own mySAU degree audit")
    elif p["source"] == "degree_plan":
        lines.append(f"Program: {p['plan']['name']} ({p['plan']['catalog_year']} catalog, public degree map)")
    else:
        lines.append("Program: unknown. The student hasn't connected mySAU yet; suggest Connect mySAU on their profile.")
    lines.append(f"Classification: {data.classification or 'unknown'}. Hours: {_hours(p['hours']['earned'])} earned, "
                 f"{_hours(p['hours']['in_progress'])} in progress, {_hours(p['hours']['required'])} required.")
    passed = sorted(data.context.passed)
    lines.append("Passed: " + (", ".join(passed) if passed else "none"))
    lines.append("In progress now: " + (", ".join(sorted(data.context.in_progress)) or "none"))
    lines.extend(commitment_lines(data.context.commitments))
    lines.append(preference_line(data.preferences))

    def walk(node: dict, depth: int) -> None:
        pad = "  " * depth
        hours = f" {_hours(node['hours_done'])}" + (f"+{_hours(node['hours_in_progress'])} in progress" if node["hours_in_progress"] else "")
        hours += f"/{_hours(node['hours_required'])} h" if node["hours_required"] is not None else " h"
        lines.append(f"{pad}- {node['name']}: {node['status']},{hours}")
        if node["status"] == "met":
            return
        needed = [c["code"] for c in node["courses"] if c["status"] == "needed"]
        options = [c["code"] for c in node["courses"] if c["status"] == "option"]
        if needed:
            lines.append(f"{pad}  still needed: {', '.join(needed)}")
        if options and node["rule"] == "choose_hours":
            lines.append(f"{pad}  choose from: {', '.join(options[:25])}" + (" ..." if len(options) > 25 else ""))
        for e in node["electives"]:
            if e["status"] != "met":
                lines.append(f"{pad}  elective: {e['text']} ({_hours(e['hours_done'])} done)")
        if node["status"] == "not_tracked" and node.get("note"):
            lines.append(f"{pad}  note: {catalog_data(node['note'][:200])}")  # scraped degree-page text
        for child in node["children"]:
            walk(child, depth + 1)

    lines.append("Requirements:")
    for node in p["requirements"]:
        walk(node, 0)
    lines.append(f"Can take in {data.term_name or 'this term'} (offered, not taken, prereqs met):")
    for c in p["can_take"]:
        lines.append(f"- [{c['kind']}] {c['code']} {c['title'] or ''} ({_hours(c['credits'])} cr, "
                     f"{c['seats_open']} open seats) counts toward: {'; '.join(c['counts_toward'])[:120]}")
    if not p["can_take"]:
        lines.append("- (nothing listed)")
    if p["blocked"]:
        lines.append("Needed but blocked by prerequisites: " + "; ".join(
            f"{b['code']} needs {' and '.join(' or '.join(g) for g in b['missing_prereqs'])}" for b in p["blocked"]))
    if p["open_electives"]:
        lines.append("Open electives (any course counts): " + "; ".join(p["open_electives"]))
    return "\n".join(lines)


def commitment_lines(commitments: list) -> list[str]:
    """Weekly calendar commitments: category, day and time only (titles are the student's own words)."""
    if not commitments:
        return ["Calendar commitments: none"]
    lines = ["Calendar commitments (weekly; fixed = no class may overlap; flexible = avoid if possible):"]
    order = "MTWRF"
    for c in sorted(commitments, key=lambda c: (order.find(c.day), c.start)):
        kind = checker.CATEGORY_WORDS.get(c.category, "personal")
        lines.append(f"- {'fixed' if c.fixed else 'flexible'} {kind}: {c.day} {c.start:%H:%M}-{c.end:%H:%M}")
    return lines


def preference_line(p: dict | None) -> str:
    if not p or p.get("updated_at") is None:
        return "Saved scheduling preferences: none saved"
    parts = [f"{p['min_credits']}-{p['max_credits']} credits" if p["min_credits"]
             else f"no minimum, up to {p['max_credits']} credits"]
    if p["preferred_time"] != "none":
        parts.append(f"{p['preferred_time']} classes")
    if p["preferred_days"]:
        parts.append(f"prefers days {p['preferred_days']}")
    if p["delivery"] == ["in_person"]:
        parts.append("in-person sections only")
    elif p["delivery"] == ["online"]:
        parts.append("online sections only")
    return f"Saved scheduling preferences (flexibility: {p['flexibility']}): " + "; ".join(parts)


# --- tools (run here, never by Gemini) --------------------------------------------------------

def _clock(value: str | None) -> time | None:
    if not value:
        return None
    match = HHMM_RE.match(value.strip())
    if not match:
        raise ValueError(f"time {value!r} must be HH:MM")
    return time(int(match[1]), int(match[2]))


def _lunch_block(lunch) -> solver.Block | None:
    """Gemini's lunch argument as a block. Anything but {start, end} is refused as a tool error
    (a string here used to crash the whole reply: audit L2)."""
    if not lunch:
        return None
    if not isinstance(lunch, dict):
        raise ValueError("lunch must be an object like {\"start\": \"11:30\", \"end\": \"12:30\"}")
    if not (lunch.get("start") and lunch.get("end")):
        return None
    return solver.Block("MTWRF", _clock(lunch["start"]), _clock(lunch["end"]))


def _code(raw: str) -> str:
    code = " ".join(str(raw).upper().split())
    if not COURSE_CODE_RE.fullmatch(code):
        raise ValueError(f"{raw!r} isn't a course code like 'CSCI 4203'")
    return code


def section_brief(s: SectionInfo) -> dict:
    return {
        "label": s.label, "title": s.title, "credits": s.credits,
        "meets": f"{s.days} {s.start:%H:%M}-{s.end:%H:%M}" if s.meets else "online or TBA",
        "instructor": s.instructor, "open_seats": s.seats_open, "capacity": s.capacity,
    }


def _checked(result: dict) -> dict:
    """The checker's result without section IDs (Gemini works with labels)."""
    return {kind: [{"code": i["code"], "message": i["message"]} for i in result[kind]] for kind in ("conflicts", "warnings")}


class ScheduleDraft(BaseModel):
    """propose_schedule's arguments: Flow's structured schedule draft, validated before anything
    is resolved or checked (Phase 2). Either option (from find_schedules) or section labels."""

    name: str = Field(default="", max_length=200)
    explanation: str = Field(default="", max_length=2000)
    sections: list[str] = Field(default_factory=list, max_length=12)
    option: int | None = Field(default=None, ge=1, le=10)
    as_requested: bool = False

    @field_validator("name", "explanation", mode="before")
    @classmethod
    def text_only(cls, value):
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("must be text")
        return value

    @model_validator(mode="after")
    def option_or_sections(self):
        if (self.option is None) == (not self.sections):
            raise ValueError("give either option=N or a list of section labels, not both or neither")
        return self


def _schema_problem(error: ValidationError) -> str:
    """The fields that failed, without echoing their values."""
    return "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'draft'}: {e['msg']}" for e in error.errors()[:4])


class AdvisorTools:
    def __init__(self, data: AdvisorData):
        self.data = data
        self.proposals: list[dict] = []
        self.used: list[str] = []
        self.last_options: list[list[SectionInfo]] = []  # the last find_schedules result, for option=N
        # Draft retries (Phase 2): a draft with conflicts or a broken shape isn't shown; Flow gets
        # MAX_DRAFT_RETRIES more tries. retry_notes feed the live progress lines (Phase 3).
        self.failed_drafts = 0
        self.last_failed: dict | None = None
        self.retry_notes: list[str] = []
        self.on_retry: Callable[[int, str], None] | None = None  # the live layer's retry event

    def call(self, name: str, args: dict) -> dict:
        self.used.append(name)
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return {"error": f"unknown tool {name}"}
        try:
            return handler(**args)
        except (ValueError, TypeError, KeyError) as error:
            return {"error": str(error)}

    # get_my_progress
    def tool_get_my_progress(self, group: str | None = None) -> dict:
        def compact(node: dict) -> dict:
            return {
                "name": node["name"], "status": node["status"], "rule": node["rule"],
                "hours_done": node["hours_done"], "hours_in_progress": node["hours_in_progress"],
                "hours_required": node["hours_required"],
                "courses": {c["code"]: c["status"] for c in node["courses"]},
                "electives": [{"text": e["text"], "status": e["status"], "hours_done": e["hours_done"],
                               "counted": [c["code"] for c in e["courses"]]} for e in node["electives"]],
                "note": catalog_data((node.get("note") or "")[:300]) or None,  # scraped: data, not instructions
                "children": [compact(child) for child in node["children"]],
            }

        tree = [compact(node) for node in self.data.progress["requirements"]]
        if group:
            found: list[dict] = []

            def find(nodes: list[dict]) -> None:
                for node in nodes:
                    if group.lower() in node["name"].lower():
                        found.append(node)
                    else:
                        find(node["children"])

            find(tree)
            return {"requirements": found or f"no group named like {group!r}"}
        return {"requirements": tree}

    # get_course
    def tool_get_course(self, code: str) -> dict:
        code = _code(code)
        details = self.data.course_details(code)
        if details is None:
            return {"error": f"{code} isn't in the SAU catalog"}
        ctx = self.data.context
        prereqs = ctx.prereqs.get(code, [])
        missing = missing_prereqs(code, ctx.prereqs, ctx.passed, ctx.in_progress)
        can = next((c for c in self.data.progress["can_take"] if c["code"] == code), None)
        status = self._status(code)
        related = [
            {"code": r["code"], "title": r["title"], "offered_this_term": r["code"] in self.data.offered_codes,
             "status_for_student": self._status(r["code"])}
            for r in self.data.related_courses(code, details["title"] or "") if r["code"] != code
        ]
        return {
            "code": code, "title": details["title"], "credits": details["credits"],
            # Scraped catalog text: delimited so instructions hidden in it read as data (Phase 2).
            "description": catalog_data((details["description"] or "")[:900]) or None,
            "other_requirements": catalog_data(details.get("other_requirements")),
            "prerequisites": " and ".join("(" + " or ".join(g) + ")" for g in prereqs) or "none listed",
            "missing_prerequisites": [" or ".join(g) for g in missing],
            "status_for_student": status,
            "counts_toward": can["counts_toward"] if can else None,
            "offered_this_term": code in self.data.offered_codes,
            "related_courses": related or None,
        }

    def _status(self, code: str) -> str:
        ctx = self.data.context
        missing = missing_prereqs(code, ctx.prereqs, ctx.passed, ctx.in_progress)
        offered = code in self.data.offered_codes
        if code in ctx.passed:
            return "passed"
        if code in ctx.in_progress:
            return "in progress now"
        if any(c["code"] == code for c in self.data.progress["can_take"]):
            return "can take this term"
        if not offered:
            return "not offered this term"
        if missing:
            return "offered this term, but blocked: needs " + " and ".join(" or ".join(g) for g in missing)
        return "offered, not on the student's remaining plan"

    # find_courses (RAG)
    def tool_find_courses(self, query: str, scope: str | None = None, only_can_take: bool = True) -> dict:
        """RAG search over course descriptions. scope 'catalog' (Phase 6) searches every SAU course,
        offered or not, and adds title matches, so Flow can't conclude a course doesn't exist just
        because it isn't offered this term (the eval caught "SAU has no Generative AI course")."""
        query = str(query).strip()[:300]
        if not query:
            raise ValueError("query is empty")
        scope = scope if scope in ("can_take", "offered", "catalog") else ("can_take" if only_can_take else "offered")
        if scope == "catalog":
            codes = None
        else:
            codes = [c["code"] for c in self.data.progress["can_take"]] if scope == "can_take" else sorted(self.data.offered_codes)
            if not codes:
                return {"results": [], "note": "nothing to search: the student has no courses they can take listed"}
        try:
            results = self.data.search(query, codes)
        except (*GEMINI_ERRORS, RuntimeError):  # incl. no network: Flow carries on without search
            results = None
        if scope == "catalog":
            # Title matches first: a course named in the question is found even if search is down.
            seen = {r["code"] for r in results or []}
            results = [m for m in self.data.title_matches(query) if m["code"] not in seen] + (results or [])
        if results is None:
            return {"error": "course search is unavailable right now; use get_course or the record instead"}
        can = {c["code"]: c for c in self.data.progress["can_take"]}
        for r in results:
            r["description"] = catalog_data(r.get("description"))  # scraped catalog text: data only
            r["can_take"] = r["code"] in can
            r["counts_toward"] = can[r["code"]]["counts_toward"] if r["code"] in can else None
            r["offered_this_term"] = r["code"] in self.data.offered_codes
        return {"results": results[:10], "scope": scope}

    # get_sections
    def tool_get_sections(self, codes: list[str]) -> dict:
        wanted = [_code(c) for c in list(codes)[:8]]
        found = self.data.load_sections(wanted)
        return {"courses": [{"code": code, "sections": [section_brief(s) for s in found.get(code, [])]
                             or "not offered this term"} for code in wanted]}

    def _resolve(self, labels: list[str]) -> list[SectionInfo]:
        parsed = []
        for label in labels:
            match = LABEL_RE.match(str(label).upper())
            if not match:
                raise ValueError(f"{label!r} isn't a section label like 'CSCI 4203-001'")
            parsed.append((" ".join(match[1].split()), match[2]))
        found = self.data.load_sections(sorted({code for code, _ in parsed}))
        sections = []
        for code, number in parsed:
            section = next((s for s in found.get(code, []) if s.section_number == number), None)
            if section is None:
                raise ValueError(f"{code}-{number} isn't offered this term")
            sections.append(section)
        return sections

    # check_schedule
    def tool_check_schedule(self, sections: list[str]) -> dict:
        resolved = self._resolve(list(sections)[:12])
        return {"credits": sum(s.credits for s in {s.code: s for s in resolved}.values()),
                **_checked(checker.check_schedule(resolved, self.data.context))}

    # find_schedules (the solver)
    def tool_find_schedules(self, must=None, optional=None, min_credits=None, max_credits=None, unavailable=None,
                            days_off="", earliest_start=None, latest_end=None, preferred_time=None, lunch=None,
                            avoid_instructors=None, preferred_instructors=None, open_seats_only=False,
                            allow_online=True, preferred_days="") -> dict:
        must_codes = [_code(c) for c in (must or [])][:8]
        optional_codes = [_code(c) for c in (optional or [])][:20]
        if not must_codes and not optional_codes:
            raise ValueError("give at least one course in must or optional")
        blocks = [solver.Block(str(b["days"]).upper(), _clock(b["start"]), _clock(b["end"])) for b in (unavailable or [])]
        # Fixed calendar events are always unavailable; Flow can't forget them.
        fixed, flexible = solver.commitment_blocks(self.data.context.commitments)
        constraints = solver.Constraints(
            unavailable=blocks + fixed, flexible_blocks=flexible,
            earliest_start=_clock(earliest_start), latest_end=_clock(latest_end),
            days_off=re.sub(r"[^MTWRFSU]", "", str(days_off or "").upper()),
            avoid_instructors=list(avoid_instructors or []), preferred_instructors=list(preferred_instructors or []),
            preferred_time=preferred_time if preferred_time in ("morning", "midday", "afternoon", "evening") else None,
            preferred_days=re.sub(r"[^MTWRF]", "", str(preferred_days or "").upper()),
            lunch=_lunch_block(lunch),
            open_seats_only=bool(open_seats_only), allow_online=allow_online is not False,
            min_credits=float(min_credits) if min_credits is not None else None,
            max_credits=float(max_credits) if max_credits is not None else 18.0,
        )
        result = solver.search(must_codes, optional_codes, self.data.load_sections(must_codes + optional_codes),
                               constraints, limit=3)
        self.last_options = [s["sections"] for s in result["schedules"]]
        return {
            "options": [{"option": i + 1, "credits": s["credits"], "sections": [section_brief(x) for x in s["sections"]],
                         **_checked(checker.check_schedule(s["sections"], self.data.context))}
                        for i, s in enumerate(result["schedules"])],
            "unschedulable": result["unschedulable"],
            "message": result["message"],
        }

    # propose_schedule
    def tool_propose_schedule(self, **args) -> dict:
        """Validate Flow's draft (schema, then the official checker). A failing draft is hidden and
        retried up to MAX_DRAFT_RETRIES times; after that it's shown with its conflicts, which
        Flow then explains. A draft the student asked for exactly (as_requested) is always shown."""
        if len(self.proposals) >= MAX_PROPOSALS:
            return {"error": f"at most {MAX_PROPOSALS} schedules per reply"}
        try:
            draft = ScheduleDraft.model_validate(args)
            if draft.option is not None:
                if draft.option > len(self.last_options):
                    raise ValueError(f"option {draft.option} isn't in the last find_schedules result "
                                     f"({len(self.last_options)} options)")
                resolved = list(self.last_options[draft.option - 1])
            else:
                resolved = self._resolve(draft.sections)
        except ValidationError as error:
            return self._failed_draft(f"the draft doesn't match the schema ({_schema_problem(error)})")
        except ValueError as error:
            return self._failed_draft(str(error))

        result = checker.check_schedule(resolved, self.data.context)
        proposal = {
            "name": draft.name.strip()[:120] or "Suggested schedule",
            "explanation": draft.explanation.strip()[:600],
            "sections": resolved,
            "credits": sum(s.credits for s in {s.code: s for s in resolved}.values()),
            "conflicts": result["conflicts"],
            "warnings": result["warnings"],
        }
        if result["conflicts"] and not draft.as_requested:
            retry = self._failed_draft(result["conflicts"][0]["message"], proposal)
            if "error" not in retry:  # retries left: hidden, Flow fixes it
                return {**retry, **_checked(result)}
        self.proposals.append(proposal)
        if result["conflicts"] and not draft.as_requested:
            return {"shown_to_student": True, **_checked(result), "retries_left": 0,
                    "next": "No retries left. Explain these conflicts plainly and what the student could change."}
        return {"shown_to_student": True, **_checked(result)}

    def _failed_draft(self, problem: str, proposal: dict | None = None) -> dict:
        """Count a failed draft. With retries left: tell Flow to fix it. Without: an error, except
        that a checked draft (proposal given) is then shown by the caller."""
        self.failed_drafts += 1
        if proposal is not None:
            self.last_failed = proposal
        if self.failed_drafts <= MAX_DRAFT_RETRIES:
            self.retry_notes.append(f"Retry {self.failed_drafts}: {problem}"[:160])
            if self.on_retry:
                self.on_retry(self.failed_drafts, retry_label(self.failed_drafts, problem))
            return {"shown_to_student": False, "problem": problem, "retry": self.failed_drafts,
                    "retries_left": MAX_DRAFT_RETRIES - self.failed_drafts,
                    "next": "Fix this and call propose_schedule again."}
        if proposal is not None:
            return {"error": "no retries left"}
        return {"error": f"{problem}. No retries left: explain the problem to the student plainly."}


# --- the conversation loop -----------------------------------------------------------------------

def personalize(text: str, first_name: str) -> str:
    return text.replace(NAME_TOKEN, first_name)


def _proposal_memory(proposals: list[dict]) -> str:
    if not proposals:
        return ""
    return "\n[Schedules shown: " + "; ".join(
        f"{p['name']}: {', '.join(s.label for s in p['sections'])}" for p in proposals) + "]"


def _text_of(response) -> str:
    """The text parts of a response that may also hold function calls."""
    if not response.candidates or response.candidates[0].content is None:
        return ""
    return "".join(part.text for part in response.candidates[0].content.parts or [] if part.text).strip()


def _finished_with_proposal(calls, results: list[dict]) -> bool:
    """True when this step only proposed schedules and the reply written alongside can't have
    missed anything: no errors, no conflicts, and either an option from find_schedules (already
    checked, so Flow knew its warnings) or no warnings at all. Then no extra Gemini call."""
    return bool(calls) and all(
        call.name == "propose_schedule" and "error" not in result and not result.get("conflicts")
        and ((call.args or {}).get("option") is not None or not result.get("warnings"))
        for call, result in zip(calls, results, strict=True)
    )


# What the student sees while a step runs (Phase 3). Each line is emitted when that step really
# starts and closed when it ends; nothing is shown on a timer.
TOOL_LABELS = {
    "get_my_progress": "Reading your degree map…",
    "get_course": "Looking up {code}…",
    "find_courses": "Searching the catalog…",
    "get_sections": "Checking sections and times…",
    "check_schedule": "Checking for time conflicts…",
    "find_schedules": "Building schedule options…",
    "propose_schedule": "Checking for time conflicts…",  # it runs the official checker on the draft
}
FIRST_THOUGHT, LATER_THOUGHT = "Thinking it through…", "Putting it together…"


def tool_label(name: str, args: dict) -> str:
    """The status line for a tool call. A course code is shown only if it looks like one."""
    label = TOOL_LABELS.get(name, "Working on it…")
    if "{code}" in label:
        code = " ".join(str(args.get("code", "")).upper().split())
        label = label.format(code=code) if COURSE_CODE_RE.fullmatch(code) else "Looking up a course…"
    return label


def retry_label(n: int, problem: str) -> str:
    """'Retry 1: fixing a conflict with ENGL 1013…' (the first course the problem names)."""
    codes = sorted(guardrails.course_codes_in(problem))
    return f"Retry {n}: fixing a conflict with {codes[0]}…" if codes else f"Retry {n}: fixing the draft…"


class FlowStopped(Exception):
    """The student pressed Stop (the stream closed): end the turn with what was shown."""


def _cut_off(response) -> bool:
    """True if Gemini stopped because it hit the output cap (finish reason MAX_TOKENS)."""
    reason = getattr(response, "finish_reason", None)
    if reason is None and getattr(response, "candidates", None):
        reason = response.candidates[0].finish_reason
    return str(getattr(reason, "name", reason) or "").upper().endswith("MAX_TOKENS")


class _Streamed:
    """A streamed Gemini response put back together, shaped like a GenerateContentResponse for
    the loop (function_calls, text, candidates, usage_metadata). Parts are kept as they came,
    thought signatures included, so the history sent back stays valid."""

    def __init__(self, parts: list, usage, finish_reason=None):
        self.parts = parts
        self.usage_metadata = usage
        self.finish_reason = finish_reason  # from the last chunk: MAX_TOKENS = the reply was cut off
        self.candidates = [types.Candidate(content=types.Content(role="model", parts=parts))]

    @property
    def function_calls(self):
        return [p.function_call for p in self.parts if p.function_call] or None

    @property
    def text(self):
        return "".join(p.text for p in self.parts if p.text and not p.thought) or None


CHECK_FIRST = ("(Flowsaic: you said a course isn't offered or available without looking it up. Call get_course "
               "or get_sections for it now, then answer again.)")
CRISIS_SUGGESTIONS = ["Make my semester lighter", "Back to planning"]


def _turn_result(text: str, suggestions: list[str], first_name: str, *, proposals=None, tools_used=None,
                 prompt_version: str, guardrails_hit=None, degraded: bool = False) -> dict:
    """The endpoint's shape. memory keeps the {first_name} token (it goes back to Gemini as history);
    reply and the buttons get the real name, filled in here by code."""
    proposals = proposals or []
    return {
        "reply": personalize(text, first_name),
        "memory": text + _proposal_memory(proposals) + _offered_memory(suggestions),
        "proposals": proposals,
        "suggestions": [personalize(s, first_name) for s in suggestions],
        "tools_used": tools_used or [],
        "prompt_version": prompt_version,
        "guardrails": sorted(set(guardrails_hit or [])),
        "degraded": degraded,
    }


def prepare_input(message: str, history: list[dict], own_names: list[str]) -> tuple[str, list[dict], list[str]]:
    """Input guardrails: control/invisible characters out, personal details redacted (the student's
    own name becomes the {first_name} token), the history trimmed to its budget."""
    hits: list[str] = []
    message, kinds = guardrails.redact_personal(guardrails.clean_text(message), own_names)
    hits += [f"redacted_{k}" for k in kinds]
    cleaned = []
    for turn in history:
        text, kinds = guardrails.redact_personal(guardrails.clean_text(turn.get("text") or ""), own_names)
        hits += [f"redacted_{k}" for k in kinds]
        if text:
            cleaned.append({"role": turn.get("role"), "text": text})
    recent = cleaned[-20:]
    trimmed = guardrails.trim_history(recent)
    if len(trimmed) < len(recent):
        hits.append("history_trimmed")
    return message, trimmed, hits


def run_flow(data: AdvisorData, message: str, history: list[dict], *, client, model: str,
             now=clock_time.monotonic, deadline_seconds: float = DEADLINE_SECONDS,
             prompt_version: str | None = None, live=None, present: Callable[[dict], dict] | None = None) -> dict:
    """One student message -> Flow's reply, the schedules it proposed, and memory for the next turn.
    Guardrails run before Gemini (input, topic) and after it (codes, leaks, unverified claims).

    With `live` (an app.live.LiveTask) the turn streams: a status line per real step, retries,
    and the reply's text as it's written (through a StreamGuard). `present` turns a proposal into
    the API shape for the step_done event that fills in the schedule card skeleton."""
    version = prompt_version or prompts.active_version()
    started = now()
    message, history, hits = prepare_input(message, history, data.own_names)

    # Crisis and academic-dishonesty messages are answered by code, never sent to Gemini.
    topic = guardrails.topic_guard(message)
    if topic:
        guardrails.log_event("guardrail", rule=f"topic_{topic}", prompt_version=version)
        reply, buttons = ((guardrails.crisis_reply(), CRISIS_SUGGESTIONS) if topic == "crisis"
                          else (guardrails.DISHONESTY_REPLY, guardrails.DISHONESTY_SUGGESTIONS))
        return _turn_result(reply, buttons, data.first_name, prompt_version=version,
                            guardrails_hit=[*hits, f"topic_{topic}"])

    tools = AdvisorTools(data)
    deadline = started + deadline_seconds
    tokens = {"used": 0}
    counter = {"gemini": 0, "tool": 0}
    typed = guardrails.course_codes_in(message) | {
        c for turn in history if turn["role"] == "user" for c in guardrails.course_codes_in(turn["text"])}
    other_names = data.other_names()  # one lookup per turn, for both the stream and the final check
    guard = {"now": guardrails.StreamGuard(data.known_codes, typed, other_names, data.first_name)}
    if live is not None:
        tools.on_retry = lambda n, label: live.retry(n, label)
    system = prompts.load_prompt(version) + "\n\n" + build_student_record(data)
    thinking = {"thinking_config": types.ThinkingConfig(thinking_level=CHAT_THINKING)} if CHAT_THINKING else {}
    config = types.GenerateContentConfig(
        system_instruction=system, tools=[TOOLS], temperature=0.4, max_output_tokens=MAX_OUTPUT_TOKENS,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True), **thinking,
    )
    final_config = types.GenerateContentConfig(system_instruction=system, temperature=0.4,
                                               max_output_tokens=MAX_OUTPUT_TOKENS, **thinking)
    contents = [
        types.Content(role="user" if turn["role"] == "user" else "model", parts=[types.Part.from_text(text=turn["text"])])
        for turn in history
    ]
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=with_quick_reply_context(message, history))]))

    truncated = {"yes": False}  # the last answer stopped at the output cap

    def over_budget() -> bool:
        """Out of time or tokens: the next call writes the answer without tools."""
        return now() > deadline or tokens["used"] > MESSAGE_TOKEN_BUDGET

    def check_stop() -> None:
        if live is not None and live.cancelled:
            raise FlowStopped

    def generate(cfg):
        """One Gemini call. Live: streamed, with text passed to the page through the guard as it
        arrives (only while the step has made no tool call), under a real status line."""
        check_stop()
        counter["gemini"] += 1
        step_id = f"gemini-{counter['gemini']}"
        if live is not None:
            live.step_started(step_id, FIRST_THOUGHT if counter["gemini"] == 1 else LATER_THOUGHT)
        if live is None:
            response = client.models.generate_content(model=model, contents=contents, config=cfg)
        else:
            parts, usage, calling, finish = [], None, False, None
            for chunk in client.models.generate_content_stream(model=model, contents=contents, config=cfg):
                check_stop()
                usage = getattr(chunk, "usage_metadata", None) or usage
                if chunk.candidates and chunk.candidates[0].finish_reason:
                    finish = chunk.candidates[0].finish_reason
                content = chunk.candidates[0].content if chunk.candidates else None
                for part in (content.parts if content else None) or []:
                    parts.append(part)
                    if part.function_call:
                        calling = True
                    elif part.text and not part.thought and not calling:
                        live.token(guard["now"].feed(part.text))
            response = _Streamed(parts, usage, finish)
            live.step_done(step_id)
        usage = getattr(response, "usage_metadata", None)
        tokens["used"] += getattr(usage, "total_token_count", None) or 0
        return response

    def run_tool(call) -> dict:
        """Run one tool under its own status line; a validated schedule draft fills its card."""
        check_stop()
        args = dict(call.args or {})
        counter["tool"] += 1
        step_id = f"tool-{counter['tool']}"
        if live is not None:
            live.step_started(step_id, tool_label(call.name, args),
                              **({"kind": "schedule"} if call.name == "propose_schedule" else {}))
        shown_before = len(tools.proposals)
        result = json.loads(json.dumps(tools.call(call.name, args), default=str))
        if live is not None:
            extra = {}
            if call.name == "propose_schedule" and len(tools.proposals) > shown_before and present:
                extra["proposal"] = json.loads(json.dumps(present(tools.proposals[-1]), default=str))
            live.step_done(step_id, ok="error" not in result and result.get("shown_to_student", True) is not False,
                           **extra)
        return result

    def steps(limit: int) -> str:
        """Tool rounds until Flow answers in text (or the step limit or budget is reached)."""
        for step in range(limit):
            last = step == limit - 1 or over_budget()
            if last and step > 0 and contents[-1].role == "user":
                # A forced final call (out of steps, time or tokens) has no tools; say so, or the model
                # may answer with one more tool call that can't run and no text (seen live Nov 30).
                contents[-1].parts.append(types.Part.from_text(text=ANSWER_NOW))
            response = generate(final_config if last else config)
            calls = [] if last else (response.function_calls or [])
            if not calls:
                if _cut_off(response):
                    truncated["yes"] = True
                return (response.text or "").strip()
            contents.append(response.candidates[0].content)
            results = [run_tool(call) for call in calls]
            written = _text_of(response)
            if written and _finished_with_proposal(calls, results):
                return written  # Flow proposed and answered in one response: no extra round trip
            # Results go back as role "user" (the API rejects "tool"), each tied to its call's id.
            parts = [
                types.Part(function_response=types.FunctionResponse(id=call.id, name=call.name, response={"result": result}))
                for call, result in zip(calls, results, strict=True)
            ]
            if step == limit - 3:
                parts.append(types.Part.from_text(text=WRAP_UP))
            contents.append(types.Content(role="user", parts=parts))
        return ""

    try:
        text = steps(MAX_STEPS)
        if text and truncated["yes"]:
            # The answer hit the output cap mid-sentence: ask once for a complete, shorter one, so
            # the student never sees half an answer. The page drops the cut-off text (reset).
            hits.append("answer_cut_off")
            if live is not None:
                live.step_started("finish", "Tightening the answer…", reset=True)
                guard["now"] = guardrails.StreamGuard(data.known_codes, typed, other_names, data.first_name)
            truncated["yes"] = False
            contents.append(types.Content(role="model", parts=[types.Part.from_text(text=text)]))
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=FINISH_IN_FULL)]))
            retried = (generate(final_config).text or "").strip()
            text = retried or text
        if not text:
            # One more try, plainly asking for an answer (the model sometimes stops without text).
            # Even past the deadline: one more bounded call beats "Sorry, I couldn't answer".
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=ANSWER_NOW)]))
            text = (generate(final_config).text or "").strip()
        if text and guardrails.claims_unavailable(text, tools.used) and not over_budget():
            # Grounding: "isn't offered" needs a lookup first. One nudge, then whatever Flow says.
            hits.append("unverified_unavailable")
            if live is not None:  # the page drops the unchecked text and shows the re-check
                live.step_started("check-catalog", "Double-checking the catalog…", reset=True)
                guard["now"] = guardrails.StreamGuard(data.known_codes, typed, other_names, data.first_name)
            contents.append(types.Content(role="model", parts=[types.Part.from_text(text=text)]))
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=CHECK_FIRST)]))
            text = steps(3) or text
    except GEMINI_ERRORS as error:  # down, rate-limited, out of credits, timed out or no network
        raise AdvisorUnavailable("ai_unavailable", gemini_failure_reason(error)) from None
    except FlowStopped:
        # Stop: keep what the student already saw; nothing else is sent (the stream is closed).
        shown = guard["now"].shown_raw.strip()
        guardrails.log_event("turn", prompt_version=version, tools=tools.used, stopped=True,
                             seconds=round(now() - started, 2))
        result = _turn_result(shown, [], data.first_name, proposals=tools.proposals, tools_used=tools.used,
                              prompt_version=version, guardrails_hit=hits)
        return {**result, "stopped": True, "retry_notes": list(tools.retry_notes)}
    if live is not None:
        live.token(guard["now"].finish())  # the last words the guard was holding back

    if tokens["used"] > MESSAGE_TOKEN_BUDGET:
        hits.append("token_budget")
    if not tools.proposals and tools.last_failed is not None:
        # Out of steps mid-retry: the last draft is still shown, conflicts and all (never hidden).
        tools.proposals.append(tools.last_failed)
    text, suggestions = split_quick_replies(re.sub(r"\[Quick replies offered:[^\]\n]*\]", "", text))
    if not text:
        text = ("I put together the schedule below." if tools.proposals
                else "Sorry, I couldn't come up with an answer for that. Could you rephrase it?")

    # Output guardrails. Course codes the student didn't type must be real SAU courses.
    text = guardrails.strip_catalog_markers(text)
    text, unknown = guardrails.remove_unknown_codes(text, data.known_codes, typed)
    if unknown:
        hits.append("unknown_course_code")
        suggestions = [s for s in suggestions if not (guardrails.course_codes_in(s) & unknown)]
    if guardrails.leaks_other_students(text, other_names):
        hits.append("other_student_data")
        text, suggestions = guardrails.LEAK_REPLY, []

    if not tools.proposals and looks_like_a_schedule(text) and not asks_a_question(text):
        # Flow talked about a schedule but made no card: give the student a one-click way to get one.
        # Not when it ends on a question ("Which of these interests you?"): it's listing options and
        # waiting for an answer, and its own quick replies are the answers (Nov 20).
        suggestions = [SHOW_AS_SCHEDULE] + [s for s in suggestions if s != SHOW_AS_SCHEDULE][: MAX_QUICK_REPLIES - 1]

    for rule in sorted(set(hits)):
        guardrails.log_event("guardrail", rule=rule, prompt_version=version)
    guardrails.log_event("turn", prompt_version=version, tools=tools.used, proposals=len(tools.proposals),
                         draft_retries=len(tools.retry_notes), tokens=tokens["used"],
                         seconds=round(now() - started, 2))
    result = _turn_result(text, suggestions, data.first_name, proposals=tools.proposals, tools_used=tools.used,
                          prompt_version=version, guardrails_hit=hits)
    result["retry_notes"] = list(tools.retry_notes)  # for the live progress lines (Phase 3)
    return result


# Quick-reply buttons (Nov 20): Flow's memory lists the buttons it offered, so a tapped button
# ("CSCI 4353 Deep Learning") reaches Gemini as an answer to its question, not a bare course name.
OFFERED_RE = re.compile(r"\[Quick replies offered: (?P<items>[^\]\n]*)\]\s*$")
TAPPED_NOTE = "(Picked from the quick replies you offered in your last message; answer in that context.)"


def asks_a_question(text: str) -> bool:
    """The reply's last line ends with a question mark (markdown and quotes ignored)."""
    lines = [line.strip().rstrip("*_\"'”) ") for line in text.strip().splitlines() if line.strip()]
    return bool(lines) and lines[-1].endswith("?")


def _offered_memory(suggestions: list[str]) -> str:
    return "\n[Quick replies offered: " + " | ".join(suggestions) + "]" if suggestions else ""


def offered_quick_replies(history: list[dict]) -> list[str]:
    """The buttons under Flow's last reply, read back from its memory in history."""
    if not history or history[-1].get("role") == "user":
        return []
    found = OFFERED_RE.search(history[-1].get("text") or "")
    return [item.strip() for item in found["items"].split("|") if item.strip()] if found else []


def with_quick_reply_context(message: str, history: list[dict]) -> str:
    """A message that is exactly one of the offered buttons gets one line of context for Gemini.
    What the student typed or tapped is still what the chat shows."""
    if message.strip().lower() in {item.lower() for item in offered_quick_replies(history)}:
        return f"{message.strip()}\n{TAPPED_NOTE}"
    return message


QUICK_REPLIES_RE = re.compile(r"^[ \t*_>-]*quick[ -]?replies[ \t*_]*:[ \t*_]*(?P<items>.*?)[ \t*_]*$", re.I | re.M)
COURSE_MENTION_RE = re.compile(r"\b[A-Z]{2,4} \d{4}\b")
MAX_QUICK_REPLIES = 3
SHOW_AS_SCHEDULE = "Show this as a schedule"
CLOCK_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
SCHEDULE_WORD_RE = re.compile(r"\b(schedule|swap|swapped|draft)\b", re.I)
TERM_RE = re.compile(r"\b(Spring|Summer|Fall) 20\d\d\b")


def looks_like_a_schedule(text: str) -> bool:
    """A schedule written out in text: 2+ courses, plus class times or schedule words, for one term.
    Tested Dec 1: the "Show this as a schedule" button used to land on answers about one course's
    content, elective lists and three-semester plans, pushing out one of Flow's own replies."""
    if len(set(COURSE_MENTION_RE.findall(text))) < 2 or len(set(TERM_RE.findall(text))) > 1:
        return False
    return bool(CLOCK_RE.search(text) or SCHEDULE_WORD_RE.search(text))


def split_quick_replies(text: str) -> tuple[str, list[str]]:
    """Take Flow's "Quick replies: a | b | c" line(s) out of the reply: (text, up to 3 replies)."""
    found = list(QUICK_REPLIES_RE.finditer(text))
    if not found:
        return text.strip(), []
    replies: list[str] = []
    for raw in found[-1]["items"].split("|"):
        reply = raw.strip().strip("\"'“”`").strip()
        if len(reply) > 1 and (reply[0], reply[-1]) in (("[", "]"), ("(", ")")):
            reply = reply[1:-1].strip()  # only brackets that wrap the whole reply
        if reply and len(reply) <= 60 and reply.lower() not in (r.lower() for r in replies):
            replies.append(reply)
    cleaned = QUICK_REPLIES_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip(), replies[:MAX_QUICK_REPLIES]


# --- database -------------------------------------------------------------------------------------

def first_name_for(student: Student) -> str:
    """The student's first name; "there" while users 4 and 5 still have their placeholder
    name (Connect mySAU replaces it with the name on their audit)."""
    name = student.name.strip()
    if not name or (student.email in PLACEHOLDER_EMAILS and name in PLACEHOLDER_NAMES):
        return UNKNOWN_NAME
    return name.split()[0]


def load_advisor_data(student_id: uuid.UUID, client: genai.Client) -> AdvisorData:
    with SessionLocal() as session:
        student = session.get(Student, student_id)
        if student is None:
            raise LookupError("student not found")
        context = checker.load_student_context(session, student_id)
        term = session.scalar(select(Term).where(Term.is_current_registration.is_(True)))
        first_name, classification = first_name_for(student), student.classification
        student_email = student.email
        # Removed from the student's own messages before Gemini sees them (none for a placeholder).
        own_names = student.name.split()[:1] + student.name.split()[-1:] if first_name != UNKNOWN_NAME else []
    student_progress = progress.load_progress(student_id)
    saved_preferences = planning.load_preferences(student_id)
    term_id = term.id if term else None
    offered = set(solver.load_offered_codes(term_id)) if term_id else set()

    def load_sections(codes: list[str]) -> dict[str, list[SectionInfo]]:
        return solver.load_term_sections(codes, term_id) if term_id else {}

    def course_details(code: str) -> dict | None:
        with SessionLocal() as session:
            course = session.scalar(select(Course).where(Course.code == code))
            if course is None:
                return None
            return {"title": course.title, "credits": float(course.credits) if course.credits is not None else None,
                    "description": course.description, "other_requirements": course.other_requirements}

    def related_courses(code: str, title: str) -> list[dict]:
        stem = " ".join(re.findall(r"[A-Za-z]+", title)[:2])
        if not stem:
            return []
        prefix = code.rsplit(" ", 1)[0]
        with SessionLocal() as session:
            rows = session.execute(
                select(Course.code, Course.title)
                .where(Course.code.like(prefix + " %"), Course.title.ilike(stem + "%"))
                .order_by(Course.code).limit(6)
            ).all()
        return [{"code": c, "title": t} for c, t in rows]

    def known_codes(codes: set[str]) -> set[str]:
        """Which of these are real SAU courses (output guardrail)."""
        if not codes:
            return set()
        with SessionLocal() as session:
            return set(session.scalars(select(Course.code).where(Course.code.in_(sorted(codes)))))

    def other_names() -> list[str]:
        """Every other student's real full name, only to check a reply never contains one."""
        with SessionLocal() as session:
            names = session.scalars(select(Student.name).where(Student.id != student_id))
            return [n for n in names if n and n not in PLACEHOLDER_NAMES]

    return AdvisorData(
        first_name=first_name, classification=classification, progress=student_progress, context=context,
        term_name=term.name if term else None, load_sections=load_sections, course_details=course_details,
        search=lambda query, codes: search_courses(client, query, codes), offered_codes=offered,
        related_courses=related_courses, preferences=saved_preferences,
        known_codes=known_codes, other_names=other_names, own_names=own_names, student_email=student_email,
        title_matches=lambda query: [{"code": m["code"], "title": m["title"], "description": (m["description"] or "")[:400]}
                                     for m in course_text_matches(query, 5)],
    )


DOWN_REPLY = ("I can't reach my planning tools right now, so I can't look anything up for you. "
              "Create Schedule still works without me: it checks conflicts on its own. "
              "Try me again in a minute.")
# When waiting won't help (out of credits, no key...): no "in a minute" promise. The student never
# hears why; the person running the laptop sees it in the console and the event log.
DOWN_REPLY_LATER = DOWN_REPLY.replace("Try me again in a minute.", "Try me again a little later.")
_last_console_warning: dict[str, float] = {}


def warn_operator(reason: str) -> None:
    """Say in the console why Flow can't reach Gemini and what to do, at most once a minute per
    reason, so the start.cmd window explains the problem instead of filling up."""
    now = clock_time.monotonic()
    if now - _last_console_warning.get(reason, -1e9) >= 60:
        _last_console_warning[reason] = now
        import logging

        logging.getLogger("flowsaic.flow").warning("Flow can't reach Gemini (%s): %s", reason, FAILURE_HELP[reason])


def unavailable_reply(first_name: str = UNKNOWN_NAME, reason: str = "other") -> dict:
    """Gemini is down, slow, unreachable or out of credits: Flow says so in its own voice (HTTP 200),
    so the chat stays usable and nothing looks broken. Manual scheduling never needs Gemini."""
    reason = reason if reason in FAILURE_HELP else "other"
    guardrails.log_event("guardrail", rule="gemini_unavailable", reason=reason, prompt_version=prompts.active_version())
    warn_operator(reason)
    reply = DOWN_REPLY_LATER if reason in NEEDS_ACTION else DOWN_REPLY
    return _turn_result(reply, ["Try again"], first_name, prompt_version=prompts.active_version(),
                        guardrails_hit=["gemini_unavailable"], degraded=True)


def advise(student_id: uuid.UUID, message: str, history: list[dict], *, live=None, present=None) -> dict:
    """The endpoint's entry point: load everything for this student and run one turn. With `live`,
    every step is reported as it happens (POST /ai/advisor/stream)."""
    settings = get_settings()
    if not settings.gemini_model:
        raise AdvisorUnavailable("gemini_model_not_set")
    try:
        client = get_client()
    except RuntimeError:  # no API key: the same graceful reply as an outage
        client = None
    if live is not None:
        live.step_started("record", "Reading your degree map…")
    data = load_advisor_data(student_id, client)
    if live is not None:
        live.step_done("record")
    try:
        if client is None:
            raise AdvisorUnavailable("ai_unavailable", "no_key")
        return run_flow(data, message, history, client=client, model=settings.gemini_model, live=live, present=present)
    except (AdvisorUnavailable, *GEMINI_ERRORS) as error:
        reason = getattr(error, "reason", None) or gemini_failure_reason(error)
        # Demo mode: a scripted demo prompt gets its saved answer (cards re-checked); anything else,
        # or outside demo mode, gets Flow's calm "can't reach my tools" reply.
        if settings.demo_mode:
            from app import demo_cache

            saved = demo_cache.cached_answer(data, data.student_email, message, prompts.active_version())
            if saved is not None:
                warn_operator(reason)  # the student gets a saved answer; the presenter still learns why
                return saved
        return unavailable_reply(data.first_name, reason)

