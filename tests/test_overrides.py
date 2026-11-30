import datetime as dt
import os
from base64 import b64encode

import pytest
from fastapi.testclient import TestClient

from app import db, main, stats
from app.plan import load_plan

DB = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")
GOOD = {"Authorization": "Basic " + b64encode(b"me:s3cret").decode(), "Origin": "http://testserver"}
MON = dt.date(2026, 11, 30)
TUE, SAT = dt.date(2026, 12, 1), dt.date(2026, 12, 5)


def test_no_overrides_changes_nothing():
    plan = load_plan()
    assert stats.week_km(plan, stats.effective(plan, {}), MON) == plan.weekly_run_km(1) == 23


def test_move_keeps_weekly_total_and_skip_lowers_it():
    plan = load_plan()
    moved = {(TUE, "quality"): ("move", MON)}  # trained Monday instead of Tuesday
    effs = stats.effective(plan, moved)
    assert stats.week_km(plan, effs, MON) == 23
    rows = stats.upcoming(plan, MON, 2, moved)
    assert rows[0]["sessions"][0]["status"] == "moved" and rows[0]["sessions"][0]["moved_from"] == TUE
    assert rows[1]["sessions"] == []  # Tuesday is now a rest day
    skipped = {(TUE, "quality"): ("skip", None)}
    assert stats.week_km(plan, stats.effective(plan, skipped), MON) == 18
    row = stats.upcoming(plan, MON, 2, skipped)[1]["sessions"][0]
    assert row["status"] == "skipped"


def test_move_to_next_week_changes_both_weeks():
    plan = load_plan()
    ov = {(SAT, "long"): ("move", dt.date(2026, 12, 8))}  # long run slides into week 2
    effs = stats.effective(plan, ov)
    assert stats.week_km(plan, effs, MON) == 13
    assert stats.week_km(plan, effs, dt.date(2026, 12, 7)) == 33


def test_validation_rules():
    plan = load_plan()
    today = MON
    ok = stats.validate_change
    assert ok(plan, today, TUE, "quality", "move", MON) is None
    assert ok(plan, today, TUE, "quality", "skip", None) is None
    assert ok(plan, today, TUE, "quality", "restore", None) is None
    assert "not in the plan" in ok(plan, today, TUE, "long", "skip", None)
    assert "different day" in ok(plan, today, TUE, "quality", "move", TUE)
    assert "inside the plan" in ok(plan, today, TUE, "quality", "move", dt.date(2026, 10, 1))
    assert "inside the plan" in ok(plan, today, TUE, "quality", "move", plan.race_date)
    assert "race" in ok(plan, today, plan.race_date, "race", "skip", None)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "s3cret")
    return TestClient(main.app, follow_redirects=False)


@DB
def test_change_endpoint_move_skip_restore_and_log(client):
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("DELETE FROM plan_overrides")
        conn.commit()
    try:
        data = {"orig_date": "2026-12-01", "stype": "quality", "back": "/"}
        r = client.post("/plan/change", headers=GOOD, data={**data, "action": "move", "new_date": "2026-11-30"})
        assert r.status_code == 303 and "Session+moved" in r.headers["location"]
        with db.connect() as conn:
            assert stats.load_overrides(conn) == {(TUE, "quality"): ("move", MON)}
        client.post("/plan/change", headers=GOOD, data={**data, "action": "skip"})
        with db.connect() as conn:
            assert stats.load_overrides(conn) == {(TUE, "quality"): ("skip", None)}
        bad = client.post("/plan/change", headers=GOOD, data={**data, "action": "move", "new_date": "2030-01-01"})
        assert "inside%20the%20plan" in bad.headers["location"]
        client.post("/plan/change", headers=GOOD, data={**data, "action": "restore"})
        with db.connect() as conn:
            assert stats.load_overrides(conn) == {}
            n = conn.execute("SELECT count(*) FROM plan_override_log WHERE orig_date = '2026-12-01'").fetchone()[0]
        assert n >= 3
        # cross-site POST refused
        assert client.post("/plan/change", headers={**GOOD, "Origin": "https://evil.example"}, data={**data, "action": "skip"}).status_code == 403
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM plan_overrides")
            conn.commit()


@DB
def test_dashboard_and_plan_show_changes(client):
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("UPDATE sync_runs SET status = 'failed' WHERE status = 'running'")
        conn.execute("DELETE FROM plan_overrides")
        conn.execute("INSERT INTO plan_overrides (orig_date, session_type, action) VALUES ('2026-12-03', 'easy', 'skip')")
        conn.commit()
    try:
        dash = client.get("/", headers=GOOD).text
        plan_page = client.get("/plan", headers=GOOD).text
        assert "Finish estimate" in dash and "Move" in dash
        assert "Skipped" in plan_page and "Restore" in plan_page
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM plan_overrides")
            conn.commit()
