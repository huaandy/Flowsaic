"""/dev pages need a session and DEV_PAGES on (AUDIT.md H2), and every error is { "error": code }
(AUDIT.md M5). No database: the routes are refused before they would query it."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import config
from app.main import app

DATA_ROUTES = [
    ("get", "/dev/stats"), ("get", "/dev/tables"), ("get", "/dev/tables/students"),
    ("get", "/dev/search?q=databases"), ("get", "/dev/courses?q=csci"), ("post", "/dev/chat"),
    ("get", "/dev/lab/sections?codes=CSCI%204203"), ("post", "/dev/lab/solve"),
]


@pytest.fixture
def client():
    return TestClient(app)


@pytest.mark.parametrize(("method", "path"), DATA_ROUTES)
def test_dev_data_needs_a_session(client, method, path):
    response = getattr(client, method)(path, **({"json": {"message": "hi"}} if method == "post" else {}))
    assert response.status_code == 401
    assert response.json() == {"error": "not_authenticated"}


@pytest.mark.parametrize(("method", "path"), [*DATA_ROUTES, ("get", "/dev")])
def test_dev_pages_off_is_404(client, monkeypatch, method, path):
    real = config.get_settings()
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(**{**real.__dict__, "dev_pages": False}))
    response = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}


def test_dev_page_itself_still_loads_signed_out(client):
    response = client.get("/dev")  # holds no data; its script redirects to / on a 401
    assert response.status_code == 200 and "text/html" in response.headers["content-type"]


def test_unknown_route_is_an_error_code(client):
    response = client.get("/no/such/route")
    assert response.status_code == 404 and response.json() == {"error": "not_found"}


def test_wrong_method_is_an_error_code(client):
    response = client.delete("/terms")
    assert response.status_code == 405 and response.json() == {"error": "method_not_allowed"}


def test_an_unexpected_bug_is_server_error_without_details(caplog):
    def boom():
        raise RuntimeError("secret student text")

    app.add_api_route("/_test_boom", boom)
    try:
        response = TestClient(app, raise_server_exceptions=False).get("/_test_boom")
    finally:
        app.router.routes.pop()
    assert response.status_code == 500 and response.json() == {"error": "server_error"}
    assert "secret student text" not in caplog.text and "RuntimeError" in caplog.text
