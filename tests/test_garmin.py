import urllib.error

import pytest

from app import garmin, sync


def test_check_succeeds_with_exchange_then_activity_call(monkeypatch, capsys):
    calls = []

    def fake_request(url, headers, method="GET"):
        calls.append((method, url, headers["Authorization"]))
        return "jwt-token\n" if method == "POST" else "[]"

    monkeypatch.setattr(garmin, "_request", fake_request)
    monkeypatch.setenv("GARMIN_API_TOKEN", "secret-key")
    assert sync.main(["--check"]) == 0
    assert calls[0][0] == "POST" and calls[0][2] == "ApiKey secret-key"
    assert calls[1][2] == "Bearer jwt-token"
    out = capsys.readouterr().out
    assert "secret-key" not in out and "jwt-token" not in out


def test_check_fails_without_real_key(monkeypatch, capsys):
    monkeypatch.setenv("GARMIN_API_TOKEN", "placeholder")
    assert sync.main(["--check"]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_check_reports_http_error_without_leaking_key(monkeypatch, capsys):
    def fake_urlopen(req, timeout=30):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(garmin.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("GARMIN_API_TOKEN", "secret-key")
    assert sync.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert "HTTP 401" in out and "secret-key" not in out


def test_without_check_flag_stays_placeholder(capsys):
    assert sync.main([]) == 0
    assert "not implemented" in capsys.readouterr().out


def test_empty_token_is_an_error(monkeypatch):
    monkeypatch.setattr(garmin, "_request", lambda *a, **k: "  ")
    with pytest.raises(garmin.GarminError):
        garmin.get_access_token("k")
