"""GET /health and the startup report (Phase 5). The checks themselves are faked here; the real
ones run against the database in test_db_integration.py's style only when Docker is up."""

from fastapi.testclient import TestClient

from app import health
from app.main import app

client = TestClient(app)

GOOD = [health.Check("Database", True, "Postgres 17.6, tables up to date (0004)", critical=True),
        health.Check("Gemini", True, "key and model set (m); not called by this check")]


def test_health_ok(monkeypatch):
    monkeypatch.setattr(health, "run_checks", lambda: GOOD)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok" and body["demo_mode"] is False
    assert body["checks"][0] == {"name": "Database", "ok": True, "detail": "Postgres 17.6, tables up to date (0004)"}


def test_a_warning_is_degraded_but_still_200(monkeypatch):
    checks = [GOOD[0], health.Check("Gemini", False, "no API key or model in .env")]
    monkeypatch.setattr(health, "run_checks", lambda: checks)
    response = client.get("/health")
    assert response.status_code == 200 and response.json()["status"] == "degraded"


def test_missing_demo_data_is_down_but_200_so_start_cmd_still_sees_the_backend(monkeypatch):
    checks = [GOOD[0], health.Check("Demo students", False, "0 of 3 demo students", critical=True)]
    monkeypatch.setattr(health, "run_checks", lambda: checks)
    response = client.get("/health")
    assert response.status_code == 200 and response.json()["status"] == "down"


def test_no_database_is_503(monkeypatch):
    checks = [health.Check("Database", False, "can't connect (OperationalError): is Docker running?", critical=True)]
    monkeypatch.setattr(health, "run_checks", lambda: checks)
    response = client.get("/health")
    assert response.status_code == 503 and response.json()["status"] == "down"


def test_run_checks_never_raises_without_a_database():
    checks = health.run_checks()  # the test settings point at a database that doesn't exist
    assert checks[0].name == "Database" and not checks[0].ok and "Docker" in checks[0].detail
    assert any(c.name == "Gemini" for c in checks)


def test_report_is_plain_ascii_and_says_what_to_do():
    text = health.report([*GOOD, health.Check("Course schedule", False, "no sections: run setup.cmd…", critical=True)])
    text.encode("ascii")  # the Windows console can't show symbols
    assert "[ OK ]  Database" in text and "[FAIL]  Course schedule" in text and "NOT READY" in text


def test_health_never_shows_secrets(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "gemini_api_key", "AIzaSECRET-test-key-0123456789")
    monkeypatch.setattr(get_settings(), "gemini_model", "m")
    body = client.get("/health").text
    assert "AIzaSECRET" not in body
