import time

import pytest
from fastapi.testclient import TestClient

from app import auth, main


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("ALLOWED_EMAILS", "Me@Example.com, other@example.com")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "oldpassword")  # must stop working once Google is on
    return TestClient(main.app, base_url="https://testserver", follow_redirects=False)


def _id_token(**over):
    import base64, json

    claims = {"iss": "https://accounts.google.com", "aud": "cid.apps.googleusercontent.com",
              "exp": time.time() + 300, "nonce": "N", "email": "me@example.com", "email_verified": True, **over}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return {"id_token": f"h.{body}.s"}


def test_sign_and_unsign_roundtrip_and_tamper(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    t = auth.sign({"email": "a@b.c"}, 60)
    assert auth.unsign(t)["email"] == "a@b.c"
    assert auth.unsign(t[:-2] + "00") is None
    assert auth.unsign(auth.sign({"email": "a@b.c"}, -5)) is None
    assert auth.unsign("garbage") is None and auth.unsign(None) is None


def test_unauthenticated_get_goes_to_login_and_password_no_longer_works(google):
    from base64 import b64encode

    assert google.get("/").headers["location"] == "/login"
    old = {"Authorization": "Basic " + b64encode(b"u:oldpassword").decode()}
    assert google.get("/", headers=old).status_code == 303
    assert google.post("/sync", data={"days": "7"}).status_code == 401
    assert google.get("/health").status_code == 200
    assert "Sign in with Google" in google.get("/login").text


def test_google_on_but_nobody_allowed_fails_closed(google, monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "")
    assert google.get("/").status_code == 503


def test_login_redirects_to_google_with_state(google):
    r = google.get("/auth/google")
    assert r.status_code == 303 and r.headers["location"].startswith("https://accounts.google.com/")
    assert "state=" in r.headers["location"] and "btw_oauth" in r.headers["set-cookie"]


def _start(google):
    r = google.get("/auth/google")
    from urllib.parse import parse_qs, urlparse

    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    nonce = auth.unsign(google.cookies.get("btw_oauth"))["nonce"]
    return state, nonce


def test_callback_success_sets_session_and_allows_pages(google, monkeypatch):
    state, nonce = _start(google)
    monkeypatch.setattr(auth, "exchange_code", lambda code, uri: _id_token(nonce=nonce))
    r = google.get(f"/auth/callback?code=abc&state={state}")
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert auth.session_email(google.cookies.get("btw_session")) == "me@example.com"
    assert google.get("/health").status_code == 200


def test_callback_rejects_bad_state_wrong_account_and_bad_claims(google, monkeypatch):
    state, nonce = _start(google)
    assert "login?error" in google.get("/auth/callback?code=abc&state=WRONG").headers["location"]
    for bad in ({"email": "stranger@example.com", "nonce": nonce}, {"aud": "someone-else", "nonce": nonce},
                {"email_verified": False, "nonce": nonce}, {"nonce": "different"}, {"exp": time.time() - 5, "nonce": nonce}):
        monkeypatch.setattr(auth, "exchange_code", lambda code, uri, b=bad: _id_token(**b))
        r = google.get(f"/auth/callback?code=abc&state={state}")
        assert "login?error" in r.headers["location"], bad
        assert "btw_session" not in r.headers.get("set-cookie", "")


def test_session_for_removed_email_stops_working(google, monkeypatch):
    token = auth.sign({"email": "me@example.com"}, 600)
    google.cookies.set("btw_session", token)
    monkeypatch.setenv("ALLOWED_EMAILS", "other@example.com")
    assert google.get("/").headers["location"] == "/login"
