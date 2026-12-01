"""'View as of' dashboard: nothing dated after the chosen day may show up."""

import datetime as dt
import os
from base64 import b64encode

import pytest
from fastapi.testclient import TestClient

from app import db, main, stats

DB = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")
GOOD = {"Authorization": "Basic " + b64encode(b"me:s3cret").decode()}
TODAY = dt.date(2026, 12, 1)


def test_parse_asof_accepts_only_past_dates():
    p = main.parse_asof
    assert p("2024-06-09", TODAY) == dt.date(2024, 6, 9)
    assert p("2026-11-30", TODAY) == dt.date(2026, 11, 30)
    for bad in (None, "", "junk", "2026-12-01", "2027-01-01", "2020-12-31", "2024-13-40"):
        assert p(bad, TODAY) is None


def test_races_have_week_before_dates():
    races = main.load_races()
    assert len(races) >= 4
    nice = next(r for r in races if "Nice" in r["name"])
    assert nice["date"] == dt.date(2024, 6, 16) and nice["week_before"] == "2024-06-09"


@DB
def test_asof_view_leaks_nothing_from_later_days():
    asof = dt.date(2019, 6, 9)  # far from real data, so only the rows below count
    ids = (999100001, 999100002, 999100003)
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (list(ids),))
        for gid, day, km in zip(ids, (asof - dt.timedelta(days=3), asof, asof + dt.timedelta(days=1)), (10, 20, 99)):
            conn.execute(
                """INSERT INTO activities (garmin_activity_id, start_time_utc, local_tz, local_date, activity_type,
                       distance_m, duration_s, elev_gain_m, avg_hr, garmin_training_load)
                   VALUES (%s, %s::date, 'Asia/Makassar', %s, 'run', %s, 3600, 100, 140, 50)""",
                (gid, day, day, km * 1000),
            )
        conn.execute("DELETE FROM daily_wellness WHERE local_date IN (%s, %s)", (asof, asof + dt.timedelta(days=1)))
        conn.execute("INSERT INTO daily_wellness (local_date, resting_hr) VALUES (%s, 44), (%s, 99)",
                     (asof, asof + dt.timedelta(days=1)))
        conn.commit()
        try:
            v = stats.asof_view(conn, asof)
            assert float(v["tiles"]["run_km_7"]) == 30.0  # the 99 km run the day after is excluded
            assert float(v["tiles"]["longest_28"]) == 20.0
            assert float(v["tiles"]["load_7"]) == 100.0
            assert v["health"]["latest"]["resting_hr"] == 44
            assert all(r["local_date"] <= asof for r in v["recent"])
            assert sum(float(w["run_km"]) for w in v["weekly"]) == 30.0
            assert v["counts"]["total"] == 2
        finally:
            conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (list(ids),))
            conn.execute("DELETE FROM daily_wellness WHERE local_date IN (%s, %s)", (asof, asof + dt.timedelta(days=1)))
            conn.commit()


@DB
def test_asof_page_renders_and_is_read_only(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "s3cret")
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("UPDATE sync_runs SET status = 'failed' WHERE status = 'running'")
        conn.commit()
    c = TestClient(main.app)
    r = c.get("/?asof=2024-06-09", headers=GOOD)
    assert r.status_code == 200
    assert "Viewing as of" in r.text and "09 Jun 2024" in r.text
    assert "Sync now" not in r.text and "/plan/change" not in r.text
    live = c.get("/?asof=not-a-date", headers=GOOD)
    assert live.status_code == 200 and "Viewing as of" not in live.text and "Sync now" in live.text
    future = c.get("/?asof=2999-01-01", headers=GOOD)
    assert "Viewing as of" not in future.text
