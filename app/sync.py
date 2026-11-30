"""Garmin sync job, run by the Render cron job.

Each run pulls the activities of the last SYNC_DAYS days (default 7), keeps what Garmin
sent untouched in garmin_raw, upserts one clean row per activity, and records the run
in sync_runs. It is safe to run twice: nothing is duplicated and your own RPE and notes
are never overwritten. `--check` only tests the Garmin connection.

GARMIN_API_TOKEN holds the personal API key (not an access token).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from app import db, garmin, wellness
from app.activities import parse_activity

PAGE_SIZE = 50
MAX_PAGES = 400  # 20,000 activities: more than any one athlete's whole history


def _key() -> str | None:
    key = os.environ.get("GARMIN_API_TOKEN", "").strip()
    return None if not key or key == "placeholder" else key


def _start(a: dict) -> datetime:
    return datetime.strptime(a["startTimeGMT"][:19].replace("T", " "), "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc
    )


def check() -> int:
    key = _key()
    if not key:
        print("FAIL: GARMIN_API_TOKEN is not set to a real Garmin personal API key")
        return 1
    try:
        for line in garmin.check_connection(key):
            print(line)
    except garmin.GarminError as err:
        print(f"FAIL: {err}")
        print("Hint: HTTP 401 or 403 usually means the key is wrong, expired or was deleted.")
        return 1
    return 0


def fetch_recent(token: str, days: int, now: datetime | None = None) -> list[dict]:
    """Activity summaries whose start is within the last `days` days, newest first."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    found: list[dict] = []
    for page in range(MAX_PAGES):
        batch = garmin.list_activities(token, start=page * PAGE_SIZE, limit=PAGE_SIZE)
        if not batch:
            break
        dated = [a for a in batch if a.get("startTimeGMT") and a.get("startTimeLocal") and a.get("activityId")]
        found.extend(a for a in dated if _start(a) >= cutoff)
        if (dated and min(_start(a) for a in dated) < cutoff) or len(batch) < PAGE_SIZE:
            break
    return found


def wellness_start(conn, end, days: int):
    """First day to pull health data for. A long backfill starts 30 days before the first stored
    activity instead of walking back through years the watch never covered."""
    first = end - timedelta(days=days)
    if days <= 400:
        return first
    earliest = conn.execute("SELECT min(local_date) FROM activities").fetchone()[0]
    return max(first, earliest - timedelta(days=30)) if earliest else first


def save_activity(conn, run_id: int, raw: dict) -> None:
    row = parse_activity(raw)
    sha = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()
    raw_id = conn.execute(
        """INSERT INTO garmin_raw (data_type, garmin_id, payload, content_sha256, sync_run_id)
           VALUES ('activity', %s, %s, %s, %s)
           ON CONFLICT (data_type, content_sha256) DO UPDATE SET sync_run_id = EXCLUDED.sync_run_id
           RETURNING id""",
        (str(row["garmin_activity_id"]), Jsonb(raw), sha, run_id),
    ).fetchone()[0]
    row["hr_zone_seconds"] = Jsonb(row["hr_zone_seconds"]) if row["hr_zone_seconds"] else None
    conn.execute(
        """INSERT INTO activities (garmin_activity_id, start_time_utc, local_tz, local_date,
               activity_type, name, duration_s, moving_s, distance_m, elev_gain_m, elev_loss_m,
               avg_hr, max_hr, garmin_training_load, hr_zone_seconds, raw_id)
           VALUES (%(garmin_activity_id)s, %(start_time_utc)s, %(local_tz)s, %(local_date)s,
               %(activity_type)s, %(name)s, %(duration_s)s, %(moving_s)s, %(distance_m)s,
               %(elev_gain_m)s, %(elev_loss_m)s, %(avg_hr)s, %(max_hr)s,
               %(garmin_training_load)s, %(hr_zone_seconds)s, %(raw_id)s)
           ON CONFLICT (garmin_activity_id) DO UPDATE SET
               start_time_utc = EXCLUDED.start_time_utc, local_tz = EXCLUDED.local_tz,
               local_date = EXCLUDED.local_date, activity_type = EXCLUDED.activity_type,
               name = EXCLUDED.name, duration_s = EXCLUDED.duration_s, moving_s = EXCLUDED.moving_s,
               distance_m = EXCLUDED.distance_m, elev_gain_m = EXCLUDED.elev_gain_m,
               elev_loss_m = EXCLUDED.elev_loss_m, avg_hr = EXCLUDED.avg_hr, max_hr = EXCLUDED.max_hr,
               garmin_training_load = EXCLUDED.garmin_training_load,
               hr_zone_seconds = EXCLUDED.hr_zone_seconds, raw_id = EXCLUDED.raw_id,
               updated_at = now()""",
        {**row, "raw_id": raw_id},
    )


def run_sync(days: int | None = None, trigger: str = "scheduled") -> int:
    key = _key()
    if not key:
        print("FAIL: GARMIN_API_TOKEN is not set to a real Garmin personal API key")
        return 1
    if not os.environ.get("DATABASE_URL"):
        print("FAIL: DATABASE_URL is not set")
        return 1
    days = days or int(os.environ.get("SYNC_DAYS", "7"))
    with db.connect() as conn:
        db.apply_schema(conn)
        run_id = conn.execute("INSERT INTO sync_runs (trigger) VALUES (%s) RETURNING id", (trigger,)).fetchone()[0]
        conn.commit()
        try:
            token = garmin.get_access_token(key)
            print("OK: key exchanged for an access token (valid about 24 h)")
            activities = fetch_recent(token, days)
            print(f"OK: Garmin returned {len(activities)} activities from the last {days} days")
            bad = []
            for a in activities:
                try:
                    with conn.transaction():  # one odd old record must not sink the whole history
                        save_activity(conn, run_id, a)
                except Exception as err:  # noqa: BLE001
                    bad.append(f"activity {a.get('activityId')}: {type(err).__name__}")
            conn.commit()
            print(f"OK: saved {len(activities) - len(bad)} of {len(activities)} activities (sync run {run_id})")
            end = datetime.now(timezone(timedelta(hours=8))).date()  # Bali local date
            result = wellness.sync_wellness(conn, run_id, token, wellness_start(conn, end, days), end)
            result["errors"] = bad + result["errors"]
            note = None
            if result["errors"]:
                note = ("partial: " + "; ".join(result["errors"][:5]))[:500]
                print(f"WARN: {len(result['errors'])} health requests failed, first: {result['errors'][0]}")
            print(f"OK: health data for {result['days']} days")
            conn.execute(
                "UPDATE sync_runs SET status = 'ok', finished_at = now(), records_fetched = %s, error = %s WHERE id = %s",
                (len(activities) + result["days"], note, run_id),
            )
            conn.commit()
            return 0
        except Exception as err:  # noqa: BLE001 - record any failure, then exit non-zero
            conn.rollback()
            message = f"{type(err).__name__}: {err}"[:500]
            conn.execute(
                "UPDATE sync_runs SET status = 'failed', finished_at = now(), error = %s WHERE id = %s",
                (message, run_id),
            )
            conn.commit()
            print(f"FAIL: {message}")
            return 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--check" in args:
        return check()
    return run_sync()


if __name__ == "__main__":
    raise SystemExit(main())
