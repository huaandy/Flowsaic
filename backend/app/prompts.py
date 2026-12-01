"""Flow's system prompt, versioned in files (backend/prompts/flow_system_<version>.md).

The active version comes from the FLOW_PROMPT_VERSION setting (default "v2"); v1 is the
Nov 17-30 prompt, kept for comparison. Every Flow turn logs the version it used (app/guardrails.py),
so a reply can always be traced back to its prompt.

The files are static text: nothing is interpolated into them. The student's details are sent
separately (the STUDENT RECORD), and the only placeholder a prompt may contain is the
{first_name} token, which code fills in AFTER Gemini answers.
"""

import re
from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
VERSION_RE = re.compile(r"^v\d+$")
HEADER_RE = re.compile(r"\A\s*<!--.*?-->\s*", re.S)  # the maintainers' note at the top of each file
DEFAULT_VERSION = "v2"


class PromptNotFound(LookupError):
    """No prompt file for that version (a typo in FLOW_PROMPT_VERSION, say)."""


def available_versions() -> list[str]:
    """Every version with a file, oldest first."""
    found = [p.stem.removeprefix("flow_system_") for p in PROMPTS_DIR.glob("flow_system_v*.md")]
    return sorted((v for v in found if VERSION_RE.match(v)), key=lambda v: int(v[1:]))


@lru_cache
def load_prompt(version: str = DEFAULT_VERSION) -> str:
    """The prompt text for a version, without its header comment. Read once, then cached."""
    if not VERSION_RE.match(version):  # a version is never a path: "v2", not "../x"
        raise PromptNotFound(version)
    path = PROMPTS_DIR / f"flow_system_{version}.md"
    if not path.is_file():
        raise PromptNotFound(version)
    return HEADER_RE.sub("", path.read_text(encoding="utf-8"), count=1).strip()


def active_version() -> str:
    """FLOW_PROMPT_VERSION if it names a real file, else the default (a bad setting never stops Flow)."""
    from app.config import get_settings

    version = (get_settings().flow_prompt_version or DEFAULT_VERSION).strip().lower()
    return version if version in available_versions() else DEFAULT_VERSION
