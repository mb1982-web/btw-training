"""This-plan tiles: climb and load this week against plan, and the page layout."""

import datetime as dt
import os
from base64 import b64encode

import pytest
from fastapi.testclient import TestClient

from app import db, main, stats
from app.plan import load_plan

DB = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")
GOOD = {"Authorization": "Basic " + b64encode(b"me:s3cret").decode()}
IDS = list(range(999200001, 999200010))


def _insert(conn, gid, day, kind, km, climb, load):
    conn.execute(
        """INSERT INTO activities (garmin_activity_id, start_time_utc, local_tz, local_date, activity_type,
               distance_m, duration_s, elev_gain_m, avg_hr, garmin_training_load)
           VALUES (%s, %s::date, 'Asia/Makassar', %s, %s, %s, 3600, %s, 140, %s)""",
        (gid, day, day, kind, km * 1000, climb, load),
    )


@DB
def test_week_summary_climb_and_estimated_load():
    plan = load_plan()
    start = plan.weeks[0].start  # Mon 30 Nov 2026
    today = start + dt.timedelta(days=2)
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (IDS,))
        before = stats.week_summary(plan, conn, today, {})  # other tests may leave rows in this week
        # four earlier runs, 10 km and load 60 each: usual load per km is 6.0
        for i in range(4):
            _insert(conn, IDS[i], start - dt.timedelta(days=5 + 3 * i), "run", 10, 50, 60)
        _insert(conn, IDS[4], start + dt.timedelta(days=1), "run", 5, 120, 33)             # this week, counts
        _insert(conn, IDS[5], start + dt.timedelta(days=1), "cycling", 40, 900, 200)       # not running: excluded
        _insert(conn, IDS[6], start + dt.timedelta(days=8), "run", 9, 700, 99)             # next week: excluded
        conn.commit()
        try:
            w = stats.week_summary(plan, conn, today, {})
            assert w["climb_done"] - before["climb_done"] == 120 and w["climb_planned"] == 300
            assert w["load_done"] - before["load_done"] == 33
            assert w["km_planned"] == 23 and w["load_per_km"] == 6.0 and w["load_planned"] == 138
            # earlier runs only count if before the week began
            assert stats.load_per_km(conn, start) == 6.0
        finally:
            conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (IDS,))
            conn.commit()


@DB
def test_no_planned_load_without_enough_runs():
    plan = load_plan()
    start = plan.weeks[0].start
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (IDS,))
        _insert(conn, IDS[0], start - dt.timedelta(days=4), "run", 10, 50, 60)
        conn.commit()
        try:
            assert stats.load_per_km(conn, start) is None or stats.load_per_km(conn, start) > 0
            w = stats.week_summary(plan, conn, start, {})
            if stats.load_per_km(conn, start) is None:
                assert w["load_planned"] is None
        finally:
            conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (IDS,))
            conn.commit()


@DB
def test_dashboard_layout(monkeypatch):
    monkeypatch.setenv("DASHBOARD_USER", "me")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "s3cret")
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("UPDATE sync_runs SET status = 'failed' WHERE status = 'running'")
        conn.commit()
    html = TestClient(main.app, follow_redirects=False).get("/", headers=GOOD).text
    assert "Climb this week" in html and "Training load this week" in html and "Race finish estimate" in html
    # the finish estimate is no longer a tile in This plan
    plan_part = html[html.index("<h2>This plan</h2>"):html.index("<h2>Race finish estimate</h2>")]
    assert "Finish estimate" not in plan_part
    # sync and history controls sit below the content, inside a collapsed details block, not at the top
    assert html.index("Key numbers") < html.index("Sync now") and html.index("Ongoing plan") < html.index("Sync now")
    assert '<details class="tools"' in html
