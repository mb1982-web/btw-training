"""Numbers shown on the web pages. Read-only queries plus small calculations.

Everything here is derived on the fly from the clean tables and the plan file.
`FORMULA_VERSION` changes whenever one of the formulas below changes.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from app.plan import Plan, Session

FORMULA_VERSION = "web-stats-1"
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


def upcoming(plan: Plan, today: dt.date, days: int = 7) -> list[dict]:
    """One row per calendar day, today first. Days with no planned session are rest days."""
    by_date: dict[dt.date, list[Session]] = {}
    for s in plan.sessions():
        by_date.setdefault(s.date, []).append(s)
    rows = []
    for i in range(days):
        d = today + dt.timedelta(days=i)
        week = plan.week_for(d)
        sessions = by_date.get(d, [])
        rows.append({
            "date": d,
            "weekday": d.strftime("%a"),
            "week": week.week if week else None,
            "phase": week.phase if week else None,
            "in_plan": week is not None,
            "sessions": [
                {"label": session_label(s), "km": s.target_km, "climb": s.target_climb_m,
                 "note": s.description, "type": s.session_type, "key": s.is_key}
                for s in sessions
            ],
        })
    return rows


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


def plan_progress(plan: Plan, conn, today: dt.date) -> dict:
    """Planned runs up to and including yesterday, and how many had a matching run.

    Today is not counted as missed. Formula: web-stats-1.
    """
    past = [s for s in plan.sessions() if s.is_run and s.date < today and s.session_type != "rest"
            and (s.target_km or 0) > 0]
    if not past:
        return {"planned": 0, "done": 0, "pct": None, "km_planned": 0.0, "km_done": 0.0}
    km = run_km_by_date(conn, min(s.date for s in past), max(s.date for s in past))
    done = [s for s in past if km.get(s.date, 0) >= DONE_SHARE * (s.target_km or 0)]
    return {
        "planned": len(past),
        "done": len(done),
        "pct": round(100 * len(done) / len(past)),
        "km_planned": round(sum(s.target_km for s in past), 1),
        "km_done": round(sum(km.get(s.date, 0) for s in past), 1),
    }


def week_summary(plan: Plan, conn, today: dt.date) -> dict | None:
    week = plan.week_for(today)
    if week is None:
        return None
    end = week.start + dt.timedelta(days=6)
    km = run_km_by_date(conn, week.start, end)
    return {
        "week": week.week, "phase": week.phase, "focus": week.focus, "cutback": week.cutback,
        "km_planned": plan.weekly_run_km(week.week), "km_done": round(sum(km.values()), 1),
        "climb_planned": week.climb_m,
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
    latest = _fetch(conn, "SELECT * FROM daily_wellness ORDER BY local_date DESC LIMIT 1")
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
           FROM daily_wellness""",
        {"t": today},
    )[0]
    return {"latest": latest[0] if latest else None, "avg": {k: (float(v) if v is not None else None) for k, v in avg.items()}}


def activity_counts(conn, today: dt.date) -> dict:
    return _fetch(
        conn,
        """SELECT count(*) AS total,
                  count(*) FILTER (WHERE local_date > %(t)s - 7) AS last_7,
                  coalesce(sum(distance_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 7), 0) / 1000.0 AS run_km_7,
                  coalesce(sum(distance_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 28), 0) / 1000.0 AS run_km_28,
                  coalesce(sum(elev_gain_m) FILTER (WHERE activity_type = ANY(%(r)s) AND local_date > %(t)s - 7), 0) AS climb_7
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
