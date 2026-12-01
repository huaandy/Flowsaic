"""Parser tests on saved snapshots (Phase 4, the part that works offline): the degree-map pages saved
in data/raw/degree_maps/ and the committed course schedule file, plus malformed rows, missing
prerequisites and duplicate course/section rows. No network, no database. Demo mode (Phase 5)
loads the same files, so these pin what the demo shows."""

from pathlib import Path

import pytest

from app.catalog.course_build import parse_prereq_text
from app.catalog.degree_maps import catalog_names, parse_program_page
from app.mysau.sections_import import parse_export, read_export

REPO = Path(__file__).resolve().parents[2]
PAGES = REPO / "data" / "raw" / "degree_maps"
SAVED_SECTIONS = REPO / "data" / "sections_spring_2027.csv"
HEADER = ("course_section,title,term,department,start_time,end_time,days,campus,building,room,"
          "instructor,level,credits,enrolled,capacity,concurrent\n")


def codes_in(groups) -> set[str]:
    found = set()
    for group in groups:
        found |= set(getattr(group, "courses", []) or [])
        found |= codes_in(getattr(group, "children", []) or [])
    return found


# --- degree maps: the saved pages demo mode rebuilds from --------------------------------------------

@pytest.mark.parametrize(("slug", "prefix"), [("computer-science", "CSCI"), ("psychology", "PSYC")])
def test_saved_degree_map_pages_still_parse(slug, prefix):
    result = parse_program_page((PAGES / f"{slug}.html").read_text(encoding="utf-8", errors="replace"), slug, catalog_names())
    assert result.skipped is None and result.programs, result.skipped
    program = result.programs[0]
    assert program.groups and any(code.startswith(prefix) for code in codes_in(program.groups))


def test_a_page_without_its_catalog_link_is_skipped_not_guessed():
    result = parse_program_page("<html><body><h1>Some program</h1><p>No degree plan link.</p></body></html>", "x")
    assert result.programs == [] and result.skipped == "no catalog Degree Plan link"


# --- the saved course schedule (the demo's data) --------------------------------------------------------

def test_the_committed_schedule_file_parses_cleanly():
    parsed = parse_export(read_export(SAVED_SECTIONS.read_bytes()))
    assert parsed.terms == {"2026-2027 - Spring": "Spring 2027"}
    assert len(parsed.sections) > 1000 and parsed.rejected == []
    keys = [(s["course_code"], s["section_number"]) for s in parsed.sections]
    assert len(keys) == len(set(keys))  # one row per section, even where the file lists a section twice


def export(*rows: str) -> bytes:
    return (HEADER + "\n".join(rows) + "\n").encode("utf-8")


def test_duplicate_section_rows_keep_one_and_report_the_extra_meeting():
    parsed = parse_export(read_export(export(
        "ZOO 2103 001,Zoology,2026-2027 - Spring,Dept,09:00:AM,09:50:AM,M W F,Main,Sci,1,Pat,UG,3.0,5,30,No",
        "ZOO 2103 001,Zoology,2026-2027 - Spring,Dept,06:00:PM,07:00:PM,R,Main,Sci,1,Pat,UG,3.0,5,30,No",
    )))
    assert [(s["course_code"], s["section_number"], s["days"]) for s in parsed.sections] == [("ZOO 2103", "001", "MWF")]
    assert len(parsed.extra_meetings) == 1


@pytest.mark.parametrize("row", [
    ",No Code,2026-2027 - Spring,Dept,09:00:AM,09:50:AM,M,Main,,,,UG,3.0,0,10,No",                    # no course code
    "ZOO 2203 001,Bad Time,2026-2027 - Spring,Dept,9 o'clock,10:00:AM,M,Main,,,,UG,3.0,0,10,No",       # unreadable time
    "ZOO 2303 001,Bad Day,2026-2027 - Spring,Dept,09:00:AM,09:50:AM,X Y,Main,,,,UG,3.0,0,10,No",        # unreadable days
])
def test_malformed_rows_are_rejected_never_guessed(row):
    good = "ZOO 1103 001,Fine,2026-2027 - Spring,Dept,09:00:AM,09:50:AM,M W F,Main,,,,UG,3.0,0,10,No"
    parsed = parse_export(read_export(export(good, row)))
    assert [s["course_code"] for s in parsed.sections] == ["ZOO 1103"]
    assert len(parsed.rejected) == 1


# --- prerequisites ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["", "None.", "Junior standing.", "Consent of instructor."])
def test_missing_or_non_course_prerequisites_block_nothing(text):
    groups, _other, review = parse_prereq_text(text)
    assert groups == [] and review == []


def test_a_lecture_lab_pair_prerequisite_stays_a_set():
    groups, _other, _review = parse_prereq_text("CHEM 1013 and CHEM 1011 or CHEM 1023 and CHEM 1021")
    assert groups == ["CHEM 1013+CHEM 1011|CHEM 1023+CHEM 1021"]
