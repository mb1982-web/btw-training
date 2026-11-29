"""Turn one Garmin activity summary into a row for the activities table."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

TYPE_NAMES = {
    "running": "run",
    "trail_running": "trail_run",
    "treadmill_running": "run",
    "strength_training": "strength",
    "hiking": "hike",
    "walking": "walk",
    "cycling": "bike",
    "lap_swimming": "swim",
    "open_water_swimming": "swim",
}


def _time(text: str) -> datetime:
    return datetime.strptime(text[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")


def local_tz_name(offset: timedelta) -> str:
    """Garmin gives local and UTC start times, not a zone name, so work one out.

    UTC+8 is Bali (Asia/Makassar). Other whole-hour offsets become Etc/GMT zones,
    which are correct for the offset but have no daylight saving. Odd offsets fall
    back to UTC. Training dates use the local clock either way.
    """
    hours = offset.total_seconds() / 3600
    if hours == 8:
        return "Asia/Makassar"
    if hours == int(hours) and hours != 0:
        return f"Etc/GMT{-int(hours):+d}"
    return "UTC"


def _int(value):
    return None if value is None else int(round(float(value)))


def _num(value):
    return None if value is None else round(float(value), 1)


def parse_activity(a: dict) -> dict:
    utc = _time(a["startTimeGMT"]).replace(tzinfo=timezone.utc)
    local = _time(a["startTimeLocal"])
    offset = local - utc.replace(tzinfo=None)
    type_obj = a.get("activityType") or {}
    type_key = type_obj.get("typeKey") or "unknown"
    zones = {f"z{i}": _int(a[f"hrTimeInZone_{i}"]) for i in range(1, 6) if a.get(f"hrTimeInZone_{i}") is not None}
    return {
        "garmin_activity_id": int(a["activityId"]),
        "start_time_utc": utc,
        "local_tz": local_tz_name(offset),
        "local_date": local.date(),
        "activity_type": TYPE_NAMES.get(type_key, type_key),
        "name": a.get("activityName"),
        "duration_s": _int(a.get("duration")),
        "moving_s": _int(a.get("movingDuration")),
        "distance_m": _num(a.get("distance")),
        "elev_gain_m": _num(a.get("elevationGain")),
        "elev_loss_m": _num(a.get("elevationLoss")),
        "avg_hr": _int(a.get("averageHR")),
        "max_hr": _int(a.get("maxHR")),
        "garmin_training_load": _num(a.get("activityTrainingLoad")),
        "hr_zone_seconds": zones or None,
    }
