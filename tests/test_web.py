import datetime as dt
import os
from base64 import b64encode

import pytest
from fastapi.testclient import TestClient

from app import db, main

DB = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")
GOOD = {"Authorization": "Basic " + b64encode(b"me:s3cret").decode()}
SAME_SITE = {"Origin": "http://testserver"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "s3cret")
    return TestClient(main.app)


def test_health_is_open_and_other_pages_closed_without_password(monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    c = TestClient(main.app)
    assert c.get("/health").status_code == 200
    r = c.get("/")
    assert r.status_code == 503 and "DASHBOARD_PASSWORD" in r.text  # fails closed, shows no data


def test_wrong_and_missing_password_are_refused(client):
    assert client.get("/").status_code == 401
    bad = {"Authorization": "Basic " + b64encode(b"me:nope").decode()}
    assert client.get("/analysis", headers=bad).status_code == 401
    assert client.get("/docs", headers=GOOD).status_code == 404


def test_post_from_another_site_is_refused(client):
    r = client.post("/sync", headers={**GOOD, "Origin": "https://evil.example"}, data={"days": "7"})
    assert r.status_code == 403
    assert client.post("/sync", headers=GOOD, data={"days": "7"}).status_code == 403  # no origin at all


def test_upcoming_has_seven_days_and_gym_days():
    from app.plan import load_plan
    from app import stats

    plan = load_plan()
    rows = stats.upcoming(plan, dt.date(2026, 11, 30), 7)
    assert [r["weekday"] for r in rows] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert rows[0]["sessions"] == []  # Monday is rest
    assert rows[2]["sessions"][0]["label"] == "Gym · lower body"
    assert rows[4]["sessions"][0]["label"] == "Gym · upper body"
    assert rows[5]["sessions"][0]["km"] == 10


@DB
def test_pages_render_with_data(client):
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("UPDATE sync_runs SET status = 'failed' WHERE status = 'running'")
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = 999000111")
        conn.execute(
            """INSERT INTO activities (garmin_activity_id, start_time_utc, local_tz, local_date, activity_type, name,
                   distance_m, duration_s, elev_gain_m, avg_hr) VALUES (999000111, now(), 'Asia/Makassar', %s, 'run',
                   'Test <b>run</b>', 5200, 1800, 120, 140)""",
            (dt.date.today(),),
        )
        conn.execute(
            """INSERT INTO daily_wellness (local_date, resting_hr, hrv_overnight_ms, sleep_s, sleep_score)
               VALUES (%s, 45, 60, 27000, 80) ON CONFLICT (local_date) DO NOTHING""",
            (dt.date.today(),),
        )
        conn.commit()
    try:
        for path in ("/", "/analysis", "/plan", "/admin"):
            r = client.get(path, headers=GOOD)
            assert r.status_code == 200, path
            assert "BTR 60K training" in r.text
        dash = client.get("/", headers=GOOD).text
        assert "Ongoing plan" in dash and "Sync now" in dash and "Weekly volume" in dash
        assert "Body Battery" not in dash and "Key numbers" in dash and "popovertarget" in dash
        assert "4-week average" in dash and "Weekly trend" not in dash
        assert "Test <b>run</b>" not in client.get("/analysis", headers=GOOD).text  # escaped
        assert "Test &lt;b&gt;run&lt;/b&gt;" in client.get("/analysis", headers=GOOD).text
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM activities WHERE garmin_activity_id = 999000111")
            conn.commit()


@DB
def test_sync_button_starts_one_sync_and_redirects(client, monkeypatch):
    started = []
    from app import sync

    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("UPDATE sync_runs SET status = 'failed' WHERE status = 'running'")
        conn.commit()

    monkeypatch.setattr(sync, "run_sync", lambda days=None, trigger="": started.append((days, trigger)) or 0)
    r = client.post("/sync", headers={**GOOD, **SAME_SITE}, data={"days": "30", "back": "/admin"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/admin?msg=Sync")
    import time

    for _ in range(20):
        if started:
            break
        time.sleep(0.05)
    assert started == [(30, "manual")]
    bad = client.post("/sync", headers={**GOOD, **SAME_SITE}, data={"days": "9999"}, follow_redirects=False)
    assert "Unknown" in bad.headers["location"]
