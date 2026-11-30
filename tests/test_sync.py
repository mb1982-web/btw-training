import os
from datetime import datetime, timedelta, timezone

import pytest

from app import activities, garmin, sync

SAMPLE = {
    "activityId": 111,
    "activityName": "Ubud Trail Run",
    "startTimeGMT": "2026-11-28 22:30:00",
    "startTimeLocal": "2026-11-29 06:30:00",
    "activityType": {"typeKey": "trail_running"},
    "distance": 11043.4,
    "duration": 4300.2,
    "movingDuration": 4200.0,
    "elevationGain": 310.5,
    "elevationLoss": 305.0,
    "averageHR": 141.4,
    "maxHR": 168,
    "activityTrainingLoad": 120.3,
    "hrTimeInZone_1": 300.0,
    "hrTimeInZone_2": 2500.0,
}


def test_parse_uses_local_clock_for_the_training_date():
    row = activities.parse_activity(SAMPLE)
    assert row["local_date"].isoformat() == "2026-11-29"   # UTC date would be 28 Nov
    assert row["local_tz"] == "Asia/Makassar"
    assert row["activity_type"] == "trail_run"
    assert row["avg_hr"] == 141 and row["distance_m"] == 11043.4
    assert row["hr_zone_seconds"] == {"z1": 300, "z2": 2500}


def test_parse_copes_with_missing_fields():
    minimal = {"activityId": 2, "startTimeGMT": "2026-11-29 01:00:00",
               "startTimeLocal": "2026-11-29 09:00:00"}
    row = activities.parse_activity(minimal)
    assert row["activity_type"] == "unknown" and row["avg_hr"] is None
    assert row["hr_zone_seconds"] is None


def test_other_offsets_get_a_zone_name():
    assert activities.local_tz_name(timedelta(hours=2)) == "Etc/GMT-2"
    assert activities.local_tz_name(timedelta(hours=-5)) == "Etc/GMT+5"
    assert activities.local_tz_name(timedelta(hours=5, minutes=30)) == "UTC"


def _at(now, days_ago, activity_id):
    start = now - timedelta(days=days_ago)
    s = start.strftime("%Y-%m-%d %H:%M:%S")
    return {**SAMPLE, "activityId": activity_id, "startTimeGMT": s, "startTimeLocal": s}


def test_fetch_recent_keeps_only_the_window(monkeypatch):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    pages = [[_at(now, 1, 1), _at(now, 6, 2), _at(now, 9, 3)]]
    monkeypatch.setattr(garmin, "list_activities", lambda token, start, limit: pages[0] if start == 0 else [])
    got = sync.fetch_recent("tok", 7, now=now)
    assert [a["activityId"] for a in got] == [1, 2]


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="needs a Postgres database")
def test_run_sync_saves_rows_twice_without_duplicates_and_keeps_rpe(monkeypatch, capsys):
    from app.db import apply_schema, connect

    now = datetime.now(timezone.utc)
    recent = _at(now, 1, 900001)
    monkeypatch.setenv("GARMIN_API_TOKEN", "secret-key")
    monkeypatch.setattr(garmin, "get_access_token", lambda key: "tok")
    monkeypatch.setattr(garmin, "list_activities", lambda token, start, limit: [recent] if start == 0 else [])
    with connect() as conn:
        apply_schema(conn)
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = 900001")
        conn.commit()

    assert sync.run_sync() == 0
    with connect() as conn:
        conn.execute("UPDATE activities SET rpe = 6, notes = 'felt good' WHERE garmin_activity_id = 900001")
        conn.commit()
    assert sync.run_sync() == 0

    with connect() as conn:
        n, rpe, notes = conn.execute(
            "SELECT count(*), max(rpe), max(notes) FROM activities WHERE garmin_activity_id = 900001"
        ).fetchone()
        runs = conn.execute("SELECT status FROM sync_runs ORDER BY id DESC LIMIT 2").fetchall()
    assert n == 1 and rpe == 6 and notes == "felt good"
    assert [r[0] for r in runs] == ["ok", "ok"]
    assert "secret-key" not in capsys.readouterr().out


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="needs a Postgres database")
def test_failure_is_recorded_and_exit_code_is_1(monkeypatch):
    from app.db import connect

    monkeypatch.setenv("GARMIN_API_TOKEN", "secret-key")

    def boom(key):
        raise garmin.GarminError("Garmin answered HTTP 401 for token")

    monkeypatch.setattr(garmin, "get_access_token", boom)
    assert sync.run_sync() == 1
    with connect() as conn:
        status, error = conn.execute("SELECT status, error FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert status == "failed" and "401" in error and "secret-key" not in error


def test_fetch_recent_skips_records_without_dates_and_pages_to_the_end(monkeypatch):
    from datetime import datetime, timezone

    from app import garmin, sync

    def act(i, date):
        return {"activityId": i, "startTimeGMT": f"{date} 05:00:00", "startTimeLocal": f"{date} 13:00:00"}

    pages = {0: [act(i, "2020-01-02") for i in range(1, 51)],
             50: [{"activityId": 999}] + [act(100 + i, "2019-05-05") for i in range(10)]}
    monkeypatch.setattr(garmin, "list_activities", lambda token, start=0, limit=50: pages.get(start, []))
    got = sync.fetch_recent("t", 7300, now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert len(got) == 60  # the dateless record is skipped, everything else is kept


def test_wellness_start_for_long_backfill_uses_first_activity():
    import os
    from datetime import date

    import pytest

    if not os.environ.get("DATABASE_URL"):
        pytest.skip("needs DATABASE_URL")
    from app import db, sync

    with db.connect() as conn:
        db.apply_schema(conn)
        earliest = conn.execute("SELECT min(local_date) FROM activities").fetchone()[0]
        end = date(2026, 12, 1)
        assert sync.wellness_start(conn, end, 7) == date(2026, 11, 24)
        if earliest:
            assert sync.wellness_start(conn, end, 20000) == date.fromordinal(earliest.toordinal() - 30)
