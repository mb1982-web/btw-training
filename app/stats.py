"""Numbers shown on the web pages. Read-only queries plus small calculations.

Everything here is derived on the fly from the clean tables and the plan file.
`FORMULA_VERSION` changes whenever one of the formulas below changes.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from app.plan import Plan, Session

FORMULA_VERSION = "web-stats-2"
RUN_TYPES = ("run", "trail_run")
DONE_SHARE = 0.5  # a planned run counts as done when a run of at least half the planned km exists that day


def today_local(plan: Plan) -> dt.date:
    return dt.datetime.now(ZoneInfo(plan.timezone)).date()


def session_label(s: Session) -> str:
    names = {"quality": "Quality run", "easy": "Easy run", "long": "Long run", "medium": "Medium run",
             "race": "Race", "rest": "Rest"}
    if s.session_type == "gym":
        return "Gym · lower body" if s.day == "wed" else "Gym · upper body"
    return names.get(s.session_type, s.session_type.title())


@dataclass(frozen=True)
class Eff:
    """A planned session after the athlete's moves and skips."""
    s: Session
    date: dt.date          # where it sits now
    status: str            # planned | moved | skipped


def load_overrides(conn) -> dict:
    cur = conn.execute("SELECT orig_date, session_type, action, new_date FROM plan_overrides")
    return {(r[0], r[1]): (r[2], r[3]) for r in cur.fetchall()}


def effective(plan: Plan, overrides: dict | None) -> list[Eff]:
    out = []
    for s in plan.sessions():
        action, new_date = (overrides or {}).get((s.date, s.session_type), (None, None))
        if action == "skip":
            out.append(Eff(s, s.date, "skipped"))
        elif action == "move" and new_date:
            out.append(Eff(s, new_date, "moved"))
        else:
            out.append(Eff(s, s.date, "planned"))
    return out


def _is_race(s: Session, plan: Plan) -> bool:
    return s.session_type == "race" or s.date == plan.race_date


def validate_change(plan: Plan, today: dt.date, orig: dt.date, stype: str, action: str,
                    new_date: dt.date | None) -> str | None:
    """None when the change is allowed, else a plain-words reason."""
    session = next((s for s in plan.sessions() if s.date == orig and s.session_type == stype), None)
    if session is None:
        return "That session is not in the plan."
    if action == "restore":
        return None
    if _is_race(session, plan):
        return "The race itself cannot be moved or skipped here."
    if action == "skip":
        return None
    if action != "move" or new_date is None:
        return "Unknown change."
    if new_date == orig:
        return "Pick a different day."
    last = plan.race_date - dt.timedelta(days=1)
    if not (max(plan.plan_start, today - dt.timedelta(days=14)) <= new_date <= last):
        return "Pick a day inside the plan (up to 14 days back, before race day)."
    return None


def upcoming(plan: Plan, today: dt.date, days: int = 7, overrides: dict | None = None) -> list[dict]:
    """One row per calendar day, today first. Days with no planned session are rest days."""
    effs = effective(plan, overrides)
    rows = []
    for i in range(days):
        d = today + dt.timedelta(days=i)
        week = plan.week_for(d)
        here = [e for e in effs if (e.date == d and e.status != "skipped") or (e.status == "skipped" and e.s.date == d)]
        rows.append({
            "date": d,
            "weekday": d.strftime("%a"),
            "week": week.week if week else None,
            "phase": week.phase if week else None,
            "in_plan": week is not None,
            "sessions": [
                {"label": session_label(e.s), "km": e.s.target_km, "climb": e.s.target_climb_m,
                 "note": e.s.description, "type": e.s.session_type, "key": e.s.is_key,
                 "status": e.status, "orig": e.s.date, "moved_from": e.s.date if e.status == "moved" else None,
                 "can_change": not _is_race(e.s, plan), "done": False}
                for e in here
            ],
        })
    return rows


def mark_done_today(conn, rows: list[dict], today: dt.date) -> None:
    """Flag today's sessions that already have a matching Garmin activity (simple same-day rule)."""
    km = run_km_by_date(conn, today, today).get(today, 0.0)
    strength = conn.execute(
        "SELECT count(*) FROM activities WHERE local_date = %s AND activity_type = 'strength'", (today,)
    ).fetchone()[0]
    for row in rows:
        if row["date"] != today:
            continue
        for s in row["sessions"]:
            if s["status"] == "skipped":
                continue
            if s["type"] == "gym":
                s["done"] = strength > 0
            elif s["km"]:
                s["done"] = km >= DONE_SHARE * s["km"]


def week_km(plan: Plan, effs: list[Eff], week_start: dt.date) -> float:
    """Planned running km sitting in the Mon-Sun window, after moves and skips (race day excluded)."""
    end = week_start + dt.timedelta(days=7)
    return round(sum(e.s.target_km or 0 for e in effs
                     if e.s.is_run and e.status != "skipped" and week_start <= e.date < end
                     and e.s.date != plan.race_date), 1)


def _fetch(conn, sql, params=()):
    cur = conn.execute(sql, params)
    cols = [c.name for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def run_km_by_date(conn, start: dt.date, end: dt.date) -> dict[dt.date, float]:
    rows = _fetch(
        conn,
        """SELECT local_date, sum(distance_m) / 1000.0 AS km FROM activities
           WHERE activity_type = ANY(%s) AND local_date BETWEEN %s AND %s GROUP BY local_date""",
        (list(RUN_TYPES), start, end),
    )
    return {r["local_date"]: float(r["km"] or 0) for r in rows}


def plan_progress(plan: Plan, conn, today: dt.date, overrides: dict | None = None) -> dict:
    """Planned runs up to and including yesterday (after moves; skipped ones leave the count),
    and how many had a matching run. Today is not counted as missed. Formula: web-stats-2."""
    effs = effective(plan, overrides)
    past = [e for e in effs if e.s.is_run and e.status != "skipped" and e.date < today
            and e.s.session_type != "rest" and (e.s.target_km or 0) > 0]
    skipped = sum(1 for e in effs if e.s.is_run and e.status == "skipped" and e.s.date < today)
    planned_days = {e.date for e in effs if e.s.is_run and e.status != "skipped" and (e.s.target_km or 0) > 0}
    first_start = min((e.date for e in effs), default=today)
    ran = run_km_by_date(conn, first_start, today - dt.timedelta(days=1)) if first_start < today else {}
    unplanned_km = round(sum(v for d, v in ran.items() if d not in planned_days), 1)
    next_run = min((e.date for e in effs if e.s.is_run and e.status != "skipped" and e.date >= today and (e.s.target_km or 0) > 0), default=None)
    extra = {"unplanned_km": unplanned_km, "next_run": next_run}
    if not past:
        return {"planned": 0, "done": 0, "pct": None, "km_planned": 0.0, "km_done": 0.0, "skipped": skipped, **extra}
    km = run_km_by_date(conn, min(e.date for e in past), max(e.date for e in past))
    done = [e for e in past if km.get(e.date, 0) >= DONE_SHARE * (e.s.target_km or 0)]
    return {
        "planned": len(past),
        "done": len(done),
        "pct": round(100 * len(done) / len(past)),
        "km_planned": round(sum(e.s.target_km for e in past), 1),
        "km_done": round(sum(km.get(e.date, 0) for e in past), 1),
        "skipped": skipped,
        **extra,
    }


def last_days(plan: Plan, conn, today: dt.date, overrides: dict | None = None, days: int = 3) -> list[dict]:
    """For each of the last `days` days up to and including today: what was planned and what Garmin recorded."""
    start = today - dt.timedelta(days=days - 1)
    planned = upcoming(plan, start, days, overrides)
    acts = _fetch(
        conn,
        """SELECT local_date, activity_type, name, distance_m, duration_s, elev_gain_m, avg_hr, garmin_training_load
           FROM activities WHERE local_date BETWEEN %s AND %s ORDER BY start_time_utc""",
        (start, today),
    )
    return [{**row, "actual": [a for a in acts if a["local_date"] == row["date"]]} for row in planned][::-1]


LOAD_FORMULA_VERSION = "plan-load-1"
LOAD_LOOKBACK_DAYS = 42   # runs used to learn your usual load per km
LOAD_MIN_RUNS = 4


def load_per_km(conn, today: dt.date) -> float | None:
    """Your usual Garmin training load per run-km: summed load / summed km over runs in the 6 weeks
    before `today` (not including today). None with fewer than LOAD_MIN_RUNS runs."""
    row = _fetch(
        conn,
        """SELECT count(*) AS n, coalesce(sum(garmin_training_load), 0) AS load, coalesce(sum(distance_m), 0) / 1000.0 AS km
           FROM activities WHERE activity_type = ANY(%s) AND garmin_training_load IS NOT NULL
             AND distance_m > 0 AND local_date >= %s AND local_date < %s""",
        (list(RUN_TYPES), today - dt.timedelta(days=LOAD_LOOKBACK_DAYS), today),
    )[0]
    if not row["n"] or row["n"] < LOAD_MIN_RUNS or not row["km"]:
        return None
    return float(row["load"]) / float(row["km"])


def week_summary(plan: Plan, conn, today: dt.date, overrides: dict | None = None) -> dict | None:
    """This plan week to date. Planned load is an estimate: the plan file has no load target, so it is
    the planned run-km times your own usual load per km (see load_per_km). Running only, so it compares
    like with like with the running load actually recorded."""
    week = plan.week_for(today)
    if week is None:
        return None
    end = week.start + dt.timedelta(days=6)
    km = run_km_by_date(conn, week.start, end)
    got = _fetch(
        conn,
        """SELECT coalesce(sum(elev_gain_m), 0) AS climb, coalesce(sum(garmin_training_load), 0) AS load
           FROM activities WHERE activity_type = ANY(%s) AND local_date BETWEEN %s AND %s""",
        (list(RUN_TYPES), week.start, end),
    )[0]
    km_planned = week_km(plan, effective(plan, overrides), week.start)
    per_km = load_per_km(conn, week.start)
    return {
        "week": week.week, "phase": week.phase, "focus": week.focus, "cutback": week.cutback,
        "km_planned": km_planned,
        "km_original": plan.weekly_run_km(week.week), "km_done": round(sum(km.values()), 1),
        "climb_planned": week.climb_m, "climb_done": round(float(got["climb"])),
        "load_done": round(float(got["load"])),
        "load_planned": round(km_planned * per_km) if per_km is not None else None,
        "load_per_km": round(per_km, 1) if per_km is not None else None,
        "load_formula": LOAD_FORMULA_VERSION,
    }


def weekly_actuals(plan: Plan, conn) -> dict[int, float]:
    first = plan.weeks[0].start
    last = plan.weeks[-1].start + dt.timedelta(days=6)
    km = run_km_by_date(conn, first, last)
    out = {}
    for w in plan.weeks:
        out[w.week] = round(sum(v for d, v in km.items() if w.start <= d < w.start + dt.timedelta(days=7)), 1)
    return out


def health_summary(conn, today: dt.date) -> dict:
    """Latest night and recent averages from daily_wellness."""
    latest = _fetch(conn, "SELECT * FROM daily_wellness WHERE local_date <= %s ORDER BY local_date DESC LIMIT 1", (today,))
    avg = _fetch(
        conn,
        """SELECT
             avg(resting_hr) FILTER (WHERE local_date > %(t)s - 7)  AS rhr_7,
             avg(resting_hr) FILTER (WHERE local_date > %(t)s - 28) AS rhr_28,
             avg(hrv_overnight_ms) FILTER (WHERE local_date > %(t)s - 7)  AS hrv_7,
             avg(hrv_overnight_ms) FILTER (WHERE local_date > %(t)s - 28) AS hrv_28,
             avg(sleep_s) FILTER (WHERE local_date > %(t)s - 7) AS sleep_7,
             avg(sleep_score) FILTER (WHERE local_date > %(t)s - 7) AS score_7,
             count(*) FILTER (WHERE local_date > %(t)s - 28 AND hrv_overnight_ms IS NOT NULL) AS hrv_days_28
           FROM daily_wellness WHERE local_date <= %(t)s""",
        {"t": today},
    )[0]
    return {"latest": latest[0] if latest else None, "avg": {k: (float(v) if v is not None else None) for k, v in avg.items()}}


def activity_counts(conn, today: dt.date) -> dict:
    return _fetch(
        conn,
        """SELECT count(*) FILTER (WHERE local_date <= %(t)s) AS total,
                  count(*) FILTER (WHERE local_date > %(t)s - 7 AND local_date <= %(t)s) AS last_7,
                  coalesce(sum(distance_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 7 AND local_date <= %(t)s), 0) / 1000.0 AS run_km_7,
                  coalesce(sum(distance_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 28 AND local_date <= %(t)s), 0) / 1000.0 AS run_km_28,
                  coalesce(sum(elev_gain_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 7 AND local_date <= %(t)s), 0) AS climb_7
           FROM activities""",
        {"t": today, "r": list(RUN_TYPES)},
    )[0]


def sync_state(conn) -> dict:
    runs = _fetch(conn, "SELECT id, trigger, started_at, finished_at, status, records_fetched, error FROM sync_runs ORDER BY id DESC LIMIT 20")
    last_ok = next((r for r in runs if r["status"] == "ok"), None)
    running = _fetch(conn, "SELECT id FROM sync_runs WHERE status = 'running' AND started_at > now() - interval '2 hours' LIMIT 1")
    return {"runs": runs, "last_ok": last_ok, "running": bool(running), "latest": runs[0] if runs else None}


def fmt_hours(seconds) -> str:
    if seconds is None:
        return "–"
    s = int(round(float(seconds)))
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


def asof_view(conn, asof: dt.date) -> dict:
    """Everything the dashboard shows 'as of' a past date. Only rows dated on or before `asof`."""
    runs = list(RUN_TYPES)
    p = {"t": asof, "r": runs}
    tiles = _fetch(
        conn,
        """SELECT
             coalesce(sum(distance_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 7), 0) / 1000.0 AS run_km_7,
             coalesce(sum(distance_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 28), 0) / 1000.0 AS run_km_28,
             coalesce(sum(elev_gain_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 28), 0) AS climb_28,
             coalesce(max(distance_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 28), 0) / 1000.0 AS longest_28,
             coalesce(sum(garmin_training_load) FILTER (WHERE local_date > %(t)s - 7), 0) AS load_7,
             coalesce(sum(garmin_training_load) FILTER (WHERE local_date > %(t)s - 28), 0) / 4.0 AS load_wk_28,
             coalesce(sum(duration_s) FILTER (WHERE local_date > %(t)s - 7), 0) AS secs_7,
             coalesce(sum(duration_s) FILTER (WHERE local_date > %(t)s - 28), 0) / 4.0 AS secs_wk_28,
             count(*) FILTER (WHERE local_date > %(t)s - 28) AS sessions_28
           FROM activities WHERE local_date <= %(t)s""",
        p,
    )[0]
    weekly = _fetch(
        conn,
        """SELECT date_trunc('week', local_date)::date AS week_start,
                  coalesce(sum(distance_m) FILTER (WHERE activity_type = ANY(%(r)s)), 0) / 1000.0 AS run_km,
                  coalesce(sum(elev_gain_m) FILTER (WHERE activity_type = ANY(%(r)s)), 0) AS climb,
                  coalesce(sum(garmin_training_load), 0) AS load,
                  coalesce(sum(duration_s), 0) AS secs,
                  count(*) AS sessions
           FROM activities WHERE local_date <= %(t)s AND local_date > %(t)s - 84
           GROUP BY 1 ORDER BY 1 DESC""",
        p,
    )
    sports = _fetch(
        conn,
        """SELECT activity_type, count(*) AS n, coalesce(sum(duration_s), 0) AS secs
           FROM activities WHERE local_date <= %(t)s AND local_date > %(t)s - 28
           GROUP BY 1 ORDER BY 3 DESC""",
        p,
    )
    recent = _fetch(
        conn,
        """SELECT local_date, activity_type, name, distance_m, duration_s, elev_gain_m, avg_hr, garmin_training_load
           FROM activities WHERE local_date <= %(t)s AND local_date > %(t)s - 14 ORDER BY start_time_utc DESC""",
        p,
    )
    return {"tiles": tiles, "weekly": weekly, "sports": sports, "recent": recent,
            "health": health_summary(conn, asof), "counts": activity_counts(conn, asof)}


def race_result(conn, activity_id: int) -> dict | None:
    rows = _fetch(conn, "SELECT name, local_date, activity_type, distance_m, duration_s FROM activities WHERE garmin_activity_id = %s", (activity_id,))
    return rows[0] if rows else None
