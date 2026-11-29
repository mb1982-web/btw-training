"""Daily health data (sleep, HRV, resting HR, stress, Body Battery) from Garmin.

Garmin's field names were not verified against a live response when this was written,
so every number is looked up by several likely names, and the full raw JSON of every
response is kept in garmin_raw. If a column comes out empty, the raw row shows the real
name and `_find` just needs one more candidate. Training readiness has no known
personal-API endpoint, so that column stays empty.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date, timedelta

from psycopg.types.json import Jsonb

from app import garmin

FORMULA_VERSION = "wellness-1"
PAUSE_S = 0.6  # gentle pace; Garmin publishes no rate limit
STRESS_CHUNK = 28  # documented max days per request
BATTERY_CHUNK = 31
SUMMARY_CHUNK = 60


def _find(obj, *names):
    """First value found under any of `names`, searching nested dicts and lists."""
    stack = [obj]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            for n in names:
                if cur.get(n) not in (None, ""):
                    return cur[n]
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(v for v in cur if isinstance(v, (dict, list)))
    return None


def _num(v):
    if isinstance(v, dict):
        v = _find(v, "value", "score")
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _int(v):
    n = _num(v)
    return None if n is None else int(round(n))


def parse_sleep(d) -> dict:
    if not d:
        return {}
    secs = _find(d, "sleepTimeSeconds", "totalSleepSeconds", "sleepDurationInSeconds", "durationInSeconds")
    score = _find(d, "overallScore", "sleepScore", "overall")
    return {"sleep_s": _int(secs), "sleep_score": _int(score)}


def parse_hrv(d) -> dict:
    if not d:
        return {}
    return {
        "hrv_overnight_ms": _num(_find(d, "lastNightAvg", "overnightAvg", "lastNight")),
        "hrv_status": _find(d, "status"),
    }


def parse_hr(d) -> dict:
    if not d:
        return {}
    return {"resting_hr": _int(_find(d, "restingHeartRate", "restingHeartRateValue"))}


def parse_battery_day(day) -> dict:
    """High/low from a Body Battery day: a values array of [timestamp, level] pairs."""
    if not day:
        return {}
    vals = _find(day, "bodyBatteryValuesArray", "bodyBatteryValues", "values")
    levels = []
    if isinstance(vals, list):
        for v in vals:
            lvl = v[1] if isinstance(v, (list, tuple)) and len(v) > 1 else (v.get("level") if isinstance(v, dict) else None)
            if isinstance(lvl, (int, float)) and lvl >= 0:
                levels.append(lvl)
    if levels:
        return {"body_battery_high": int(max(levels)), "body_battery_low": int(min(levels))}
    return {
        "body_battery_high": _int(_find(day, "bodyBatteryHighestValue", "highestValue", "highest")),
        "body_battery_low": _int(_find(day, "bodyBatteryLowestValue", "lowestValue", "lowest")),
    }


def parse_stress_day(day) -> dict:
    return {"stress_avg": _int(_find(day, "overallStressLevel", "avgStressLevel", "averageStressLevel"))} if day else {}


def day_of(item) -> str | None:
    v = _find(item, "calendarDate", "date", "startGMT")
    return str(v)[:10] if v else None


def _save_raw(conn, run_id, data_type, day, payload) -> int:
    sha = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return conn.execute(
        """INSERT INTO garmin_raw (data_type, garmin_id, payload, content_sha256, sync_run_id)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (data_type, content_sha256) DO UPDATE SET sync_run_id = EXCLUDED.sync_run_id
           RETURNING id""",
        (data_type, day, Jsonb(payload), sha, run_id),
    ).fetchone()[0]


COLUMNS = ["resting_hr", "hrv_overnight_ms", "hrv_status", "sleep_s", "sleep_score",
           "body_battery_high", "body_battery_low", "stress_avg"]


def upsert_day(conn, day: str, fields: dict, raw_id: int | None) -> None:
    vals = {c: fields.get(c) for c in COLUMNS}
    # COALESCE keeps what an earlier call already filled in
    conn.execute(
        f"""INSERT INTO daily_wellness (local_date, {", ".join(COLUMNS)}, raw_id)
            VALUES (%(d)s, {", ".join("%(" + c + ")s" for c in COLUMNS)}, %(raw)s)
            ON CONFLICT (local_date) DO UPDATE SET
              {", ".join(f"{c} = COALESCE(EXCLUDED.{c}, daily_wellness.{c})" for c in COLUMNS)},
              raw_id = COALESCE(EXCLUDED.raw_id, daily_wellness.raw_id), updated_at = now()""",
        {**vals, "d": day, "raw": raw_id},
    )


def _chunks(start: date, end: date, size: int):
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=size - 1), end)
        yield cur, nxt
        cur = nxt + timedelta(days=1)


def _try(errors: list, label: str, fn):
    try:
        return fn()
    except garmin.GarminError as err:
        errors.append(f"{label}: {err}")
        return None


def sync_wellness(conn, run_id: int, token: str, start: date, end: date, pause=None, today: date | None = None) -> dict:
    """Pull health data for start..end (inclusive). Returns {'days': n, 'errors': [...]}."""
    pause = time.sleep if pause is None else pause
    today = today or end
    errors: list[str] = []
    get = lambda p: (pause(PAUSE_S), garmin.get_json_retry(token, p))[1]  # noqa: E731

    # ranged endpoints first
    for a, b in _chunks(start, end, STRESS_CHUNK):
        data = _try(errors, f"stress {a}", lambda: get(f"/usersummary-service/stats/stress/daily/{a}/{b}"))
        for item in data if isinstance(data, list) else []:
            if d := day_of(item):
                upsert_day(conn, d, parse_stress_day(item), _save_raw(conn, run_id, "stress", d, item))
    for a, b in _chunks(start, end, BATTERY_CHUNK):
        data = _try(errors, f"body battery {a}", lambda: get(
            f"/wellness-service/wellness/bodyBattery/reports/daily?startDate={a}&endDate={b}"))
        for item in data if isinstance(data, list) else []:
            if d := day_of(item):
                upsert_day(conn, d, parse_battery_day(item), _save_raw(conn, run_id, "body_battery", d, item))
    for a, b in _chunks(start, end, SUMMARY_CHUNK):
        data = _try(errors, f"daily summaries {a}", lambda: get(
            f"/usersummary-service/v2/dailysummaries?startDate={a}&endDate={b}"))
        for item in data if isinstance(data, list) else (data or {}).get("dailySummaries", []) if isinstance(data, dict) else []:
            if d := day_of(item):
                f = parse_hr(item)
                f.update({k: v for k, v in parse_stress_day(item).items() if v is not None})
                upsert_day(conn, d, f, _save_raw(conn, run_id, "daily_summary", d, item))

    # per-day endpoints: sleep, HRV, heart rate (skip old days already stored when backfilling)
    have = {r[0].isoformat() for r in conn.execute(
        "SELECT local_date FROM daily_wellness WHERE sleep_s IS NOT NULL AND local_date < %s",
        (today - timedelta(days=3),)).fetchall()}
    n = 0
    day = start
    while day <= end:
        ds = day.isoformat()
        if ds not in have:
            raw_id = None
            fields: dict = {}
            for kind, path, parser in (
                ("sleep", f"/sleep-service/sleep/dailySleep?date={ds}", parse_sleep),
                ("hrv", f"/hrv-service/hrv/{ds}", parse_hrv),
                ("heart_rate", f"/wellness-service/wellness/dailyHeartRate?date={ds}", parse_hr),
            ):
                data = _try(errors, f"{kind} {ds}", lambda p=path: get(p))
                if data:
                    rid = _save_raw(conn, run_id, kind, ds, data)
                    raw_id = rid if kind == "sleep" else raw_id
                    fields.update({k: v for k, v in parser(data).items() if v is not None})
            if fields:
                upsert_day(conn, ds, fields, raw_id)
            conn.commit()
            n += 1
        day += timedelta(days=1)
    conn.commit()
    return {"days": n, "errors": errors}
