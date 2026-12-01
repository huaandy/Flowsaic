"""Record Flow's saved demo answers (backend/demo/flow_cache.json) for DEMO_MODE (Phase 5).

Asks the real Flow (Gemini) each scripted demo prompt as demo user 1 (Andy Hua, a made-up
record), one fresh conversation per prompt, and saves the reply text (with the {first_name}
token, never the name), the quick replies and each schedule card as section labels. Nothing
is saved to the student. Costs a handful of Gemini calls; re-run after changing the prompt or
the demo data. A prompt that fails keeps its previous saved answer.

Run from backend/:   uv run python ..\\scripts\\record_flow_cache.py
"""

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sqlalchemy import select  # noqa: E402

from app import advisor, demo_cache, demo_seed, prompts  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Student  # noqa: E402

MEMORY_EXTRAS = re.compile(r"\n\[(?:Schedules shown|Quick replies offered):[^\]]*\]", re.S)


def main() -> None:
    student = demo_seed.ANDY
    with SessionLocal() as session:
        student_id = session.scalar(select(Student.id).where(Student.email == student.email))
    if student_id is None:
        sys.exit("Demo user 1 isn't in the database. Run setup.cmd (or seed_demo.py) first.")
    first_name = student.name.split()[0]
    previous = {e["prompt"]: e for e in demo_cache.load(demo_cache.CACHE_PATH)["answers"]}
    answers = []
    for prompt in demo_cache.SCRIPTED_PROMPTS:
        print(f"- {prompt[:70]}")
        result = advisor.advise(student_id, prompt, [])
        if result.get("degraded"):
            print("  Gemini couldn't be reached; keeping the previous saved answer, if any.")
            if prompt in previous:
                answers.append(previous[prompt])
            continue
        # memory holds the {first_name} token; drop the bracketed extras the page doesn't show.
        text = MEMORY_EXTRAS.sub("", result["memory"]).strip()
        answers.append({
            "student_email": student.email,
            "prompt": prompt,
            "prompt_version": result["prompt_version"],
            "text": text,
            "suggestions": [s.replace(first_name, advisor.NAME_TOKEN) for s in result["suggestions"]],
            "proposals": [{"name": p["name"], "explanation": p["explanation"],
                           "sections": [s.label for s in p["sections"]]} for p in result["proposals"]],
        })
        print(f"  saved: {len(text)} characters, {len(result['proposals'])} schedule card(s)")
    payload = {
        "about": "Saved Flow answers for DEMO_MODE when Gemini is unreachable. Demo user 1 only (made-up "
                 "record). Written by scripts/record_flow_cache.py; cards are re-checked at use.",
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": get_settings().gemini_model,
        "prompt_version": prompts.active_version(),
        "answers": answers,
    }
    demo_cache.CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    demo_cache.CACHE_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(answers)} of {len(demo_cache.SCRIPTED_PROMPTS)} answers to {demo_cache.CACHE_PATH}")


if __name__ == "__main__":
    main()
