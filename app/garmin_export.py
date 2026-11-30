"""Load a Garmin "export all my data" zip (the DI_CONNECT folder) into the database.

Only the JSON files named below are read; everything else in the zip is ignored.
Activities that already exist are left alone (the API copy is richer). Daily health
values only fill empty columns, so a re-import or an API sync never loses anything.
Units in the export differ from the API: distance and elevation are in centimetres,
durations in milliseconds, and times are epoch milliseconds.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from app import activities

FORMULA_VERSION = "export-1"
MAX_ZIP_BYTES = 200 * 1024 * 1024
MAX_MEMBER_BYTES = 150 * 1024 * 1024

PATTERNS = {
    "activities": re.compile(r"summarizedActivities.*\.json$"),
    "readiness": re.compile(r"TrainingReadinessDTO.*\.json$"),
    "load": re.compile(r"MetricsAcuteTrainingLoad.*\.json$"),
    "uds": re.compile(r"UDSFile.*\.json$"),
    "sleep": re.compile(r"sleepData.*\.json$"),
    "health": re.compile(r"healthStatusData.*\.json$"),
}


def _read_members(data: bytes) -> dict[str, list]:
    """Parsed JSON per kind, found by file name anywhere in the zip."""
    found: dict[str, list] = {k: [] for k in PATTERNS}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = info.filename.rsplit("/", 1)[-1]
            for kind, pat in PATTERNS.items():
                if pat.search(name):
                    if info.file_size > MAX_MEMBER_BYTES:
                        raise ValueError(f"{name} is too large")
                    found[kind].append(json.loads(z.read(info)))
    return found


def _ms_to_text(ms) -> str:
    return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def to_api_shape(a: dict) -> dict:
    """Convert one export activity to the dict shape app.activities.parse_activity expects."""
    def per(v, div):
        return None if v is None else float(v) / div
    return {
        "activityId": a["activityId"],
        "activityName": a.get("name"),
        "startTimeGMT": _ms_to_text(a["startTimeGmt"]),
        "startTimeLocal": _ms_to_text(a["startTimeLocal"]),  # local clock stored as if UTC
        "activityType": {"typeKey": a.get("activityType") or "unknown"},
        "duration": per(a.get("duration"), 1000),
        "movingDuration": per(a.get("movingDuration"), 1000),
        "distance": per(a.get("distance"), 100),
        "elevationGain": per(a.get("elevationGain"), 100),
        "elevationLoss": per(a.get("elevationLoss"), 100),
        "averageHR": a.get("avgHr"),
        "maxHR": a.get("maxHr"),
        "activityTrainingLoad": a.get("activityTrainingLoad"),
    }


def _raw(conn, run_id: int, data_type: str, gid: str, payload) -> int:
    sha = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return conn.execute(
        """INSERT INTO garmin_raw (data_type, garmin_id, payload, content_sha256, sync_run_id)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (data_type, content_sha256) DO UPDATE SET sync_run_id = EXCLUDED.sync_run_id
           RETURNING id""",
        (data_type, gid, Jsonb(payload), sha, run_id),
    ).fetchone()[0]


def import_activity(conn, run_id: int, rec: dict) -> bool:
    """Insert one activity unless it exists. Returns True when a row was added."""
    row = activities.parse_activity(to_api_shape(rec))
    raw_id = _raw(conn, run_id, "activity_export", str(row["garmin_activity_id"]), rec)
    cur = conn.execute(
        """INSERT INTO activities (garmin_activity_id, start_time_utc, local_tz, local_date,
               activity_type, name, duration_s, moving_s, distance_m, elev_gain_m, elev_loss_m,
               avg_hr, max_hr, garmin_training_load, hr_zone_seconds, raw_id)
           VALUES (%(garmin_activity_id)s, %(start_time_utc)s, %(local_tz)s, %(local_date)s,
               %(activity_type)s, %(name)s, %(duration_s)s, %(moving_s)s, %(distance_m)s,
               %(elev_gain_m)s, %(elev_loss_m)s, %(avg_hr)s, %(max_hr)s,
               %(garmin_training_load)s, NULL, %(raw_id)s)
           ON CONFLICT (garmin_activity_id) DO NOTHING""",
        {**row, "raw_id": raw_id},
    )
    return cur.rowcount == 1


DAY_COLUMNS = ["resting_hr", "hrv_overnight_ms", "hrv_status", "sleep_s", "sleep_score",
               "training_readiness", "body_battery_high", "body_battery_low", "stress_avg",
               "acute_load", "chronic_load", "acwr", "acwr_status"]


def _fill_day(conn, day: str, fields: dict, raw_id: int | None) -> None:
    fields = {k: v for k, v in fields.items() if v is not None}
    if not fields:
        return
    cols = list(fields)
    conn.execute(
        f"""INSERT INTO daily_wellness (local_date, {", ".join(cols)}, raw_id)
            VALUES (%(d)s, {", ".join("%(" + c + ")s" for c in cols)}, %(raw)s)
            ON CONFLICT (local_date) DO UPDATE SET
              {", ".join(f"{c} = COALESCE(daily_wellness.{c}, EXCLUDED.{c})" for c in cols)},
              raw_id = COALESCE(daily_wellness.raw_id, EXCLUDED.raw_id), updated_at = now()""",
        {**fields, "d": day, "raw": raw_id},
    )


def _i(v):
    return None if v is None else int(round(float(v)))


def parse_uds(r: dict) -> dict:
    out = {"resting_hr": _i(r.get("restingHeartRate"))}
    for agg in (r.get("allDayStress") or {}).get("aggregatorList", []):
        if agg.get("type") == "TOTAL" and agg.get("averageStressLevel", -1) >= 0:
            out["stress_avg"] = _i(agg["averageStressLevel"])
    stats = {s.get("bodyBatteryStatType"): s.get("statsValue")
             for s in (r.get("bodyBattery") or {}).get("bodyBatteryStatList", [])}
    out["body_battery_high"] = _i(stats.get("HIGHEST"))
    out["body_battery_low"] = _i(stats.get("LOWEST"))
    return out


def parse_sleep(r: dict) -> dict:
    secs = sum(r.get(k) or 0 for k in ("deepSleepSeconds", "lightSleepSeconds", "remSleepSeconds"))
    return {"sleep_s": secs or None, "sleep_score": _i((r.get("sleepScores") or {}).get("overallScore"))}


def parse_health(r: dict) -> dict:
    for m in r.get("metrics", []):
        if m.get("type") == "HRV" and m.get("value") is not None:
            return {"hrv_overnight_ms": float(m["value"]), "hrv_status": m.get("status")}
    return {}


def parse_load(r: dict) -> dict:
    ratio = r.get("dailyAcuteChronicWorkloadRatio")
    return {"acute_load": _i(r.get("dailyTrainingLoadAcute")), "chronic_load": _i(r.get("dailyTrainingLoadChronic")),
            "acwr": None if ratio is None else round(float(ratio), 2), "acwr_status": r.get("acwrStatus")}


def import_zip(conn, run_id: int, data: bytes) -> dict:
    """Import everything useful from the zip. Returns counts for the admin page."""
    found = _read_members(data)
    counts = {"activities_in_export": 0, "activities_added": 0, "activities_failed": 0, "days": 0}
    for chunk in found["activities"]:
        recs = chunk[0].get("summarizedActivitiesExport", []) if chunk and isinstance(chunk[0], dict) else []
        for rec in recs:
            counts["activities_in_export"] += 1
            try:
                with conn.transaction():
                    counts["activities_added"] += import_activity(conn, run_id, rec)
            except Exception:  # noqa: BLE001 - one odd record must not sink the import
                counts["activities_failed"] += 1

    days: dict[str, dict] = {}
    raws: dict[str, list] = {}

    def put(day, fields, kind, rec):
        days.setdefault(day, {}).update({k: v for k, v in fields.items() if v is not None})
        raws.setdefault(day, []).append((kind, rec))

    for chunk in found["uds"]:
        for r in chunk:
            put(r["calendarDate"], parse_uds(r), "uds", r)
    for chunk in found["sleep"]:
        for r in chunk:
            put(r["calendarDate"], parse_sleep(r), "sleep_export", r)
    for chunk in found["health"]:
        for r in chunk:
            put(r["calendarDate"], parse_health(r), "health_status_export", r)
    for chunk in found["load"]:
        for r in chunk:
            put(_ms_to_text(r["calendarDate"])[:10], parse_load(r), "training_load_export", r)
    latest: dict[str, dict] = {}
    for chunk in found["readiness"]:
        for r in chunk:  # several per day: the last one of the day is the settled score
            if r["calendarDate"] not in latest or r["timestamp"] > latest[r["calendarDate"]]["timestamp"]:
                latest[r["calendarDate"]] = r
    for day, r in latest.items():
        put(day, {"training_readiness": _i(r.get("score"))}, "training_readiness_export", r)

    for day in sorted(days):
        with conn.transaction():
            raw_id = _raw(conn, run_id, raws[day][0][0] + "_day", day, [x[1] for x in raws[day]])
            _fill_day(conn, day, days[day], raw_id)
        counts["days"] += 1
    return counts


def run_import(conn, data: bytes) -> dict:
    run_id = conn.execute("INSERT INTO sync_runs (trigger) VALUES ('import') RETURNING id").fetchone()[0]
    conn.commit()
    try:
        counts = import_zip(conn, run_id, data)
        note = f"added {counts['activities_added']} of {counts['activities_in_export']} activities, {counts['days']} health days"
        if counts["activities_failed"]:
            note += f"; {counts['activities_failed']} activities skipped"
        conn.execute(
            "UPDATE sync_runs SET status='ok', finished_at=now(), records_fetched=%s, error=%s WHERE id=%s",
            (counts["activities_added"] + counts["days"], note, run_id),
        )
        conn.commit()
        return counts
    except Exception as err:  # noqa: BLE001
        conn.rollback()
        conn.execute("UPDATE sync_runs SET status='failed', finished_at=now(), error=%s WHERE id=%s",
                     (f"{type(err).__name__}: {err}"[:500], run_id))
        conn.commit()
        raise
