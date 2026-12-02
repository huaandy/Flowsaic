"""Checker edge cases for the demo's stable core (AUDIT.md Phase 1): TBA/online sections, back-to-back
classes, labs beside their lectures, one course in two sections, empty schedules. Pure; no database."""

import uuid
from datetime import time

from app.checker import Commitment, check_schedule
from tests.test_checker import codes, section, student


def test_empty_schedule_has_nothing_to_report():
    assert check_schedule([], student()) == {"conflicts": [], "warnings": []}


def test_back_to_back_classes_are_not_a_conflict():
    first = section("CSCI 3103", days="MWF", start=(9, 0), end=(9, 50))
    second = section("MATH 2753", days="MWF", start=(9, 50), end=(10, 40))  # starts the minute the first ends
    assert codes(check_schedule([first, second], student()), "conflicts") == []


def test_one_minute_of_overlap_is_a_conflict():
    first = section("CSCI 3103", days="MWF", start=(9, 0), end=(9, 51))
    second = section("MATH 2753", days="MWF", start=(9, 50), end=(10, 40))
    assert codes(check_schedule([first, second], student()), "conflicts") == ["time_overlap"]


def test_online_and_tba_sections_never_conflict():
    timed = section("CSCI 3103", days="MW", start=(10, 0), end=(11, 15))
    online = section("ENGL 1123", "029", days=None, start=None, end=None)
    days_no_times = section("HIST 2013", "H01", days="MW", start=None, end=None)  # concurrent-credit rows
    other_online = section("PSYC 2003", "029", days=None, start=None, end=None)
    result = check_schedule([timed, online, days_no_times, other_online], student())
    assert result == {"conflicts": [], "warnings": []}


def test_online_sections_never_hit_a_commitment():
    work = Commitment(uuid.uuid4(), "M", time(8), time(17), "work", fixed=True)
    online = section("ENGL 1123", "029", days=None, start=None, end=None)
    context = student()
    context.commitments = [work]
    assert check_schedule([online], context) == {"conflicts": [], "warnings": []}


def test_a_lab_beside_its_lecture_is_fine():
    # SAU gives labs their own course code (CHEM 1021 lab, CHEM 1023 lecture), so they're two courses.
    lecture = section("CHEM 1023", days="TR", start=(9, 30), end=(10, 50))
    lab = section("CHEM 1021", "001L", days="W", start=(12, 10), end=(15, 0), credits=1)
    result = check_schedule([lecture, lab], student())
    assert result == {"conflicts": [], "warnings": []}


def test_a_lab_that_overlaps_its_lecture_is_a_time_overlap():
    lecture = section("CHEM 1023", days="TR", start=(9, 30), end=(10, 50))
    lab = section("CHEM 1021", "002L", days="R", start=(10, 0), end=(12, 50), credits=1)
    assert codes(check_schedule([lecture, lab], student()), "conflicts") == ["time_overlap"]


def test_same_course_in_two_sections_is_one_duplicate_not_an_overlap():
    a = section("MATH 3043", "001", days="MWF", start=(10, 0), end=(10, 50))
    b = section("MATH 3043", "002", days="MWF", start=(10, 0), end=(10, 50))  # same time as well
    result = check_schedule([a, b], student())
    assert codes(result, "conflicts") == ["duplicate_course"]
    assert result["conflicts"][0]["section_ids"] == [a.id, b.id]


def test_duplicate_sections_count_their_credits_once():
    six_courses = [section(f"ZOO {code}", days=None, start=None, end=None)
                   for code in ("1003", "1013", "1023", "1033", "1043", "1053")]  # 6 x 3 = 18 credits
    second_section = section("ZOO 1003", "002", days=None, start=None, end=None)
    result = check_schedule([*six_courses, second_section], student())
    assert "over_credit_limit" not in codes(result, "warnings")  # still 18 credits, not 21
    assert codes(result, "conflicts") == ["duplicate_course"]


def test_three_way_overlap_reports_every_pair():
    a = section("ZOO 1003", days="MW", start=(10, 0), end=(10, 50))
    b = section("ZOO 2003", days="MW", start=(10, 0), end=(10, 50))
    c = section("ZOO 3003", days="M", start=(10, 30), end=(11, 20))
    assert codes(check_schedule([a, b, c], student()), "conflicts") == ["time_overlap"] * 3


def test_flexible_commitment_only_warns_and_fixed_blocks():
    class_ = section("PSYC 4043", days="MWF", start=(10, 0), end=(10, 50))
    study = Commitment(uuid.uuid4(), "W", time(9, 30), time(11), "personal_study", fixed=False)
    job = Commitment(uuid.uuid4(), "F", time(10, 50), time(12), "work", fixed=True)  # back-to-back: no clash
    context = student()
    context.commitments = [study, job]
    result = check_schedule([class_], context)
    assert codes(result, "conflicts") == []
    assert codes(result, "warnings") == ["commitment_overlap_flexible"]
    assert "personal/study" in result["warnings"][0]["message"]


def test_online_only_never_takes_a_section_that_lists_meeting_days():
    # Dec 1: "all online" put ENGL 1123-092 (MTWRF, no times listed) on the card as online.
    from types import SimpleNamespace

    from app import solver

    section = SimpleNamespace(capacity=20, seats_open=5, instructor="Staff", meets=False, days="MTWRF")
    assert solver.why_not(section, solver.Constraints(online_only=True)) == "meets in person (times not listed)"
    online = SimpleNamespace(capacity=20, seats_open=5, instructor="Staff", meets=False, days=None)
    assert solver.why_not(online, solver.Constraints(online_only=True)) is None
