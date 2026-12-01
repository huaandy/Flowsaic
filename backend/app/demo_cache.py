"""Saved Flow answers for the scripted demo prompts (Phase 5): if Gemini can't be reached during
the demo (Wi-Fi, quota, an outage), DEMO_MODE answers these few prompts from
backend/demo/flow_cache.json instead of the "can't reach my tools" reply.

Honest by construction:
- The answers were written by Flow (the real model) for demo user 1, recorded with
  scripts/record_flow_cache.py, and the reply says it's a saved answer (`cached: true`, shown
  on the page).
- Schedule cards are stored as section labels only. Each time, they are resolved against today's
  sections and run through the official checker, so a card is never stale or unchecked. A
  section that no longer exists drops that card.
- Only exact scripted prompts match (case, spacing and punctuation ignored), and only for the
  student they were recorded for. The file holds a demo student's made-up record, never real
  student data, and the {first_name} token instead of a name.
"""

import json
import re
from functools import lru_cache
from pathlib import Path

from app import checker, guardrails

CACHE_PATH = Path(__file__).resolve().parents[1] / "demo" / "flow_cache.json"

# The demo script: the AI Advisor page's four starter buttons and the flagship request.
# Keep the starters in sync with STARTERS in frontend/src/pages/AIAdvisor.tsx.
SCRIPTED_PROMPTS = [
    "Help me build my schedule for next semester. Pick courses that keep me on track for my degree, "
    "and ask me anything you need to know.",
    "Review my degree progress. What do I still need?",
    "What courses should I take next semester?",
    "Help me explore electives that fit my interests.",
    "Build me about 15 hours with no Friday classes",
]


def normalize(text: str) -> str:
    """Lowercase letters and digits only, single spaces: the match ignores punctuation and case."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


@lru_cache
def load(path: Path = CACHE_PATH) -> dict:
    """The saved answers, read once. A missing or broken file means no saved answers."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"answers": []}
    return data if isinstance(data.get("answers"), list) else {"answers": []}


def lookup(student_email: str, message: str, cache: dict | None = None) -> dict | None:
    """The saved answer for this student and prompt, if there is one."""
    wanted = normalize(message)
    for entry in (cache or load())["answers"]:
        if entry.get("student_email") == student_email and normalize(entry.get("prompt", "")) == wanted:
            return entry
    return None


def rebuild_proposals(entry: dict, data) -> list[dict]:
    """The saved cards against today's sections, each checked again by the official checker."""
    from app.advisor import AdvisorTools  # late import: advisor imports this module

    tools = AdvisorTools(data)
    proposals = []
    for saved in entry.get("proposals", []):
        try:
            sections = tools._resolve(list(saved.get("sections", []))[:12])
        except ValueError:
            continue  # a section left the schedule since it was recorded: drop the card
        if not sections:
            continue
        result = checker.check_schedule(sections, data.context)
        proposals.append({
            "name": str(saved.get("name", "Suggested schedule"))[:120],
            "explanation": str(saved.get("explanation", ""))[:600],
            "sections": sections,
            "credits": sum(s.credits for s in {s.code: s for s in sections}.values()),
            "conflicts": result["conflicts"], "warnings": result["warnings"],
        })
    return proposals


def cached_answer(data, student_email: str, message: str, prompt_version: str) -> dict | None:
    """A full Flow result from a saved answer, or None when this prompt has none."""
    from app.advisor import _turn_result

    entry = lookup(student_email, message)
    if entry is None:
        return None
    guardrails.log_event("guardrail", rule="cached_answer", prompt_version=prompt_version)
    result = _turn_result(str(entry.get("text", "")), [str(s) for s in entry.get("suggestions", [])][:3],
                          data.first_name, proposals=rebuild_proposals(entry, data),
                          prompt_version=str(entry.get("prompt_version", prompt_version)),
                          guardrails_hit=["gemini_unavailable", "cached_answer"], degraded=True)
    return {**result, "cached": True}
