from fastapi.testclient import TestClient

from app.main import app


def test_health():
    resp = TestClient(app).get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_api_docs_are_not_exposed():
    assert TestClient(app).get("/docs").status_code == 404
