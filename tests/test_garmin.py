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


def test_empty_token_is_an_error(monkeypatch):
    monkeypatch.setattr(garmin, "_request", lambda *a, **k: "  ")
    with pytest.raises(garmin.GarminError):
        garmin.get_access_token("k")


def _flaky(monkeypatch, outcomes):
    """Make garmin._request answer from `outcomes` in order: an int is an HTTP error code, a str a token."""
    waits, calls = [], []

    def fake_request(url, headers, method="GET"):
        calls.append(url)
        o = outcomes[len(calls) - 1]
        if isinstance(o, int):
            raise garmin.GarminError(f"Garmin answered HTTP {o}", code=o)
        if o is None:
            raise garmin.GarminError("Could not reach Garmin: timed out")
        return o

    monkeypatch.setattr(garmin, "_request", fake_request)
    monkeypatch.setattr(garmin, "SLEEP", waits.append)
    return waits, calls


def test_token_retries_server_errors_then_succeeds(monkeypatch):
    waits, calls = _flaky(monkeypatch, [504, None, "tok\n"])
    assert garmin.get_access_token("k") == "tok"
    assert len(calls) == 3 and waits == [5, 20]


def test_token_gives_up_after_three_tries(monkeypatch):
    waits, calls = _flaky(monkeypatch, [500, 500, 500])
    with pytest.raises(garmin.GarminError, match="HTTP 500"):
        garmin.get_access_token("k")
    assert len(calls) == 3 and waits == [5, 20]


def test_token_does_not_retry_a_bad_key(monkeypatch):
    waits, calls = _flaky(monkeypatch, [401, "tok"])
    with pytest.raises(garmin.GarminError, match="HTTP 401"):
        garmin.get_access_token("k")
    assert len(calls) == 1 and waits == []
