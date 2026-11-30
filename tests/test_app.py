from fastapi.testclient import TestClient

from app.main import app


def test_health():
    resp = TestClient(app).get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_api_docs_are_not_exposed(monkeypatch):
    # with a password set and given, /docs still does not exist; without it the gate answers first
    from base64 import b64encode

    monkeypatch.setenv("DASHBOARD_PASSWORD", "x")
    auth = {"Authorization": "Basic " + b64encode(b"u:x").decode()}
    assert TestClient(app).get("/docs", headers=auth).status_code == 404
