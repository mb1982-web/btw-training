import os
from datetime import date

import pytest

from app import garmin, wellness

DB = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")


def test_parsers_find_nested_fields():
    assert wellness.parse_sleep({"dailySleepDTO": {"sleepTimeSeconds": 27000, "sleepScores": {"overall": {"value": 81}}}}) == {
        "sleep_s": 27000, "sleep_score": 81}
    assert wellness.parse_hrv({"hrvSummary": {"lastNightAvg": 52, "status": "BALANCED"}}) == {
        "hrv_overnight_ms": 52.0, "hrv_status": "BALANCED"}
    assert wellness.parse_hr({"restingHeartRate": 47}) == {"resting_hr": 47}
    assert wellness.parse_battery_day({"bodyBatteryValuesArray": [[1, 20], [2, 95], [3, 40]]}) == {
        "body_battery_high": 95, "body_battery_low": 20}
    assert wellness.parse_stress_day({"values": {"overallStressLevel": 31}}) == {"stress_avg": 31}
    assert wellness.parse_sleep(None) == {}


def test_chunks_respect_limits():
    chunks = list(wellness._chunks(date(2026, 1, 1), date(2026, 3, 1), 28))
    assert all((b - a).days + 1 <= 28 for a, b in chunks)
    assert chunks[0][0] == date(2026, 1, 1) and chunks[-1][1] == date(2026, 3, 1)


def test_retry_waits_on_429(monkeypatch):
    calls = []

    def fake(token, path):
        calls.append(path)
        if len(calls) < 3:
            raise garmin.GarminError("HTTP 429", code=429, retry_after=2)
        return '{"ok": 1}'

    waits = []
    monkeypatch.setattr(garmin, "get_json", fake)
    assert garmin.get_json_retry("t", "/x", sleep=waits.append) == {"ok": 1}
    assert waits == [2, 2]


def test_empty_body_is_none(monkeypatch):
    monkeypatch.setattr(garmin, "get_json", lambda t, p: "")
    assert garmin.get_json_retry("t", "/x") is None


def test_non_retryable_error_raises(monkeypatch):
    def boom(t, p):
        raise garmin.GarminError("HTTP 403", code=403)

    monkeypatch.setattr(garmin, "get_json", boom)
    with pytest.raises(garmin.GarminError):
        garmin.get_json_retry("t", "/x", sleep=lambda s: None)


@DB
def test_sync_wellness_stores_rows(monkeypatch):
    from app import db

    def fake(token, path):
        if "sleep-service" in path:
            return '{"dailySleepDTO": {"sleepTimeSeconds": 25200, "sleepScores": {"overall": {"value": 77}}}}'
        if "hrv-service" in path:
            return '{"hrvSummary": {"lastNightAvg": 55, "status": "BALANCED"}}'
        if "dailyHeartRate" in path:
            return '{"restingHeartRate": 46}'
        if "stress" in path:
            return '[{"calendarDate": "2026-11-28", "values": {"overallStressLevel": 29}}]'
        if "bodyBattery" in path:
            return '[{"date": "2026-11-28", "bodyBatteryValuesArray": [[1, 15], [2, 90]]}]'
        return "[]"

    monkeypatch.setattr(garmin, "get_json", fake)
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("DELETE FROM daily_wellness")
        run_id = conn.execute("INSERT INTO sync_runs (trigger) VALUES ('manual') RETURNING id").fetchone()[0]
        res = wellness.sync_wellness(conn, run_id, "t", date(2026, 11, 28), date(2026, 11, 29), pause=lambda s: None)
        assert res["errors"] == []
        row = conn.execute(
            "SELECT resting_hr, hrv_overnight_ms, sleep_s, sleep_score, body_battery_high, body_battery_low, stress_avg "
            "FROM daily_wellness WHERE local_date = '2026-11-28'").fetchone()
        assert row == (46, 55, 25200, 77, 90, 15, 29)
        conn.rollback()
