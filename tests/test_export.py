"""Garmin export import, using made-up data only."""

import io
import json
import os
import zipfile
from datetime import datetime, timezone

import pytest

from app import db, garmin_export


def ms(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000


def make_zip(**extra):
    run = {"activityId": 900001, "name": "Test Run", "activityType": "running",
           "startTimeGmt": ms("2026-05-01 22:00:00"), "startTimeLocal": ms("2026-05-02 06:00:00"),
           "duration": 3_600_000.0, "movingDuration": 3_500_000.0, "distance": 1_000_000.0,
           "elevationGain": 12_345.0, "elevationLoss": 11_000.0, "avgHr": 150.0, "maxHr": 170.0,
           "activityTrainingLoad": 123.4}
    files = {
        "x/DI-Connect-Fitness/a_1_summarizedActivities.json": [{"summarizedActivitiesExport": [run]}],
        "x/DI-Connect-Metrics/TrainingReadinessDTO_1.json": [
            {"calendarDate": "2026-09-16", "timestamp": "2026-09-15T16:00:00.0", "score": 20},
            {"calendarDate": "2026-09-16", "timestamp": "2026-09-15T20:00:00.0", "score": 55}],
        "x/DI-Connect-Metrics/MetricsAcuteTrainingLoad_1.json": [
            {"calendarDate": ms("2026-09-16 00:00:00"), "dailyTrainingLoadAcute": 232,
             "dailyTrainingLoadChronic": 219, "dailyAcuteChronicWorkloadRatio": 1.04, "acwrStatus": "OPTIMAL"}],
        "x/DI-Connect-Aggregator/UDSFile_1.json": [
            {"calendarDate": "2026-09-16", "restingHeartRate": 49,
             "allDayStress": {"aggregatorList": [{"type": "TOTAL", "averageStressLevel": 18}]},
             "bodyBattery": {"bodyBatteryStatList": [{"bodyBatteryStatType": "HIGHEST", "statsValue": 100},
                                                     {"bodyBatteryStatType": "LOWEST", "statsValue": 30}]}}],
        "x/DI-Connect-Wellness/sleepData_1.json": [
            {"calendarDate": "2026-09-16", "deepSleepSeconds": 7200, "lightSleepSeconds": 14400,
             "remSleepSeconds": 3600, "awakeSleepSeconds": 900, "sleepScores": {"overallScore": 86}}],
        "x/DI-Connect-Wellness/healthStatusData_1.json": [
            {"calendarDate": "2026-09-16", "metrics": [{"type": "HRV", "value": 60.0, "status": "IN_RANGE"}]}],
        "x/other/ignored.json": [{"calendarDate": "2026-09-16"}],
    }
    files.update(extra)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, payload in files.items():
            z.writestr(name, json.dumps(payload))
    return buf.getvalue()


DB = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")


@pytest.fixture
def conn():
    with db.connect() as c:
        db.apply_schema(c)
        for t in ("activities", "daily_wellness"):
            c.execute(f"DELETE FROM {t}")
        c.commit()
        yield c


def test_to_api_shape_converts_units():
    a = garmin_export.to_api_shape({"activityId": 1, "startTimeGmt": ms("2026-05-01 22:00:00"),
                                    "startTimeLocal": ms("2026-05-02 06:00:00"), "distance": 1_000_000.0,
                                    "duration": 60_000.0, "elevationGain": 5000.0, "activityType": "running"})
    assert a["distance"] == 10_000.0 and a["duration"] == 60.0 and a["elevationGain"] == 50.0


@DB
def test_import_adds_activity_and_health(conn):
    counts = garmin_export.run_import(conn, make_zip())
    assert counts["activities_added"] == 1 and counts["days"] == 1
    act = conn.execute("SELECT activity_type, distance_m, elev_gain_m, duration_s, local_date, local_tz FROM activities").fetchone()
    assert act[0] == "run" and float(act[1]) == 10000.0 and float(act[2]) == 123.5 and act[3] == 3600
    assert str(act[4]) == "2026-05-02" and act[5] == "Asia/Makassar"
    d = conn.execute("""SELECT resting_hr, stress_avg, body_battery_high, body_battery_low, sleep_s, sleep_score,
                        hrv_overnight_ms, training_readiness, acute_load, chronic_load, acwr FROM daily_wellness""").fetchone()
    assert d[:6] == (49, 18, 100, 30, 25200, 86) and float(d[6]) == 60.0
    assert d[7] == 55 and d[8:10] == (232, 219) and float(d[10]) == 1.04


@DB
def test_import_is_repeatable_and_does_not_overwrite(conn):
    garmin_export.run_import(conn, make_zip())
    conn.execute("UPDATE activities SET name = 'mine'")
    conn.execute("UPDATE daily_wellness SET resting_hr = 40")
    conn.commit()
    counts = garmin_export.run_import(conn, make_zip())
    assert counts["activities_added"] == 0
    assert conn.execute("SELECT count(*) FROM activities").fetchone()[0] == 1
    assert conn.execute("SELECT name FROM activities").fetchone()[0] == "mine"
    assert conn.execute("SELECT resting_hr FROM daily_wellness").fetchone()[0] == 40


@DB
def test_bad_zip_marks_run_failed(conn):
    with pytest.raises(Exception):
        garmin_export.run_import(conn, b"not a zip")
    assert conn.execute("SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()[0] == "failed"
