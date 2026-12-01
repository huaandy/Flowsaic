"""find_courses scopes (Phase 6). The eval caught Flow saying "SAU has no course called Generative AI
and Language Models" because its search only covered courses offered this term; scope 'catalog'
searches every course and matches titles. No database, no Gemini."""

from app.advisor import AdvisorTools
from tests.test_advisor import make_data

GENAI = {"code": "CSCI 4363", "title": "Generative AI and Language Models", "description": "Transformers and LLMs."}


def tools(searched):
    data = make_data()

    def search(query, codes):
        searched.append(codes)
        return [{"code": "CSCI 4353", "title": "Deep Learning", "credits": 3.0, "description": "Neural nets", "distance": 0.2}]

    data.search = search
    data.title_matches = lambda query: [GENAI] if "generative" in query.lower() else []
    return AdvisorTools(data)


def test_default_scope_is_what_the_student_can_take():
    searched = []
    result = tools(searched).call("find_courses", {"query": "security"})
    assert result["scope"] == "can_take" and searched == [["CSCI 4203", "MATH 3043", "CSCI 4353"]]


def test_offered_scope_and_the_older_flag():
    searched = []
    t = tools(searched)
    t.call("find_courses", {"query": "x", "scope": "offered"})
    t.call("find_courses", {"query": "x", "only_can_take": False})
    assert searched[0] == searched[1] == sorted(["CSCI 4203", "MATH 3043", "CSCI 4353"])


def test_catalog_scope_finds_a_course_that_isnt_offered_by_its_title():
    searched = []
    result = tools(searched).call("find_courses", {"query": "Generative AI and Language Models", "scope": "catalog"})
    assert searched == [None]  # the whole catalog
    first = result["results"][0]
    assert first["code"] == "CSCI 4363" and first["offered_this_term"] is False and first["can_take"] is False
    assert first["description"].startswith("<catalog_text>")  # still marked as data


def test_catalog_title_matches_survive_a_search_outage():
    t = tools([])

    def down(query, codes):
        raise RuntimeError("no network")

    t.data.search = down
    result = t.call("find_courses", {"query": "generative ai", "scope": "catalog"})
    assert [r["code"] for r in result["results"]] == ["CSCI 4363"]
    assert "error" in t.call("find_courses", {"query": "security"})  # other scopes say search is down
