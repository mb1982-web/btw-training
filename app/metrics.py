"""Key numbers for the top of the dashboard: this week against your own 4-week norm.

Every metric has a value (last 7 days), a baseline (your average over the last 4 weeks),
twelve weekly values for a sparkline, a status, and the hover text that explains it. The
dashboard draws these three ways (rings, bars, sparklines); this module only computes.
"""

from __future__ import annotations

import datetime as dt
import math

from app.stats import RUN_TYPES, _fetch

WEEKS = 12

# key: (label, unit, decimals, kind) - kind "load": more is more stress; "recovery_up": higher is better;
# "recovery_down": lower is better
SPEC = {
    "run_km": ("Running", "km", 1, "load"),
    "climb": ("Climb", "m", 0, "load"),
    "time": ("Time trained", "h", 1, "load"),
    "load": ("Training load", "", 0, "load"),
    "rhr": ("Resting HR", "bpm", 0, "recovery_down"),
    "hrv": ("HRV", "ms", 0, "recovery_up"),
    "sleep": ("Sleep", "h", 1, "recovery_up"),
}

HELP = {
    "run_km": "Kilometres run in the last 7 days (road, trail and treadmill). The marker is your average week over the last 4 weeks, so you can see at a glance whether this week is bigger or smaller than your norm.",
    "climb": "Metres climbed while running in the last 7 days, from the watch's altimeter. Treadmill runs add nothing. Compared with your average week over the last 4 weeks.",
    "time": "Total time of all training in the last 7 days, every sport including gym and bike, against your average week over the last 4 weeks.",
    "load": "Training load is Garmin's own number for each activity. It is based on how much oxygen your body needs to recover afterwards, estimated from your heart rate across the whole activity and your fitness profile. Here it is the sum of Garmin's numbers for every activity in the last 7 days. We do not recompute it. It has no unit and is only meaningful against your own history: your marathon scored about 360 and an hour of easy cycling about 95. A week well above your 4-week average (more than about 15% to 30%) is the usual early warning for overdoing it.",
    "rhr": "Average resting heart rate over the last 7 days against the last 4 weeks. A sustained rise of a few beats often goes with fatigue, illness or poor sleep. Lower than your norm is normal during a good block.",
    "hrv": "Average overnight heart-rate variability over the last 7 days against the last 4 weeks. Higher than your norm usually means well recovered; a falling average suggests stress or fatigue. Garmin only reports it for part of your history.",
    "sleep": "Average sleep per night over the last 7 days against the last 4 weeks. Counts deep, light and REM sleep and excludes time awake.",
    "form": "A forecast of how fast you could run a half marathon, a marathon and your goal race if you raced today, from the last 90 days of runs: your pace at a given heart rate, how it changes with distance, and how it changes with climb. The goal race is beyond what the data shows, so it adds a slowing rate for ultra distance and a time cost for climbing; both are rules of thumb. It ignores heat, night, food and terrain. It ran 3-10% slower than your real times on four past races.",
}

STATUS_TEXT = {"low": "below your norm", "ok": "in your normal range", "high": "above your norm", "alert": "well above your norm"}


def _status(kind: str, value, base) -> str:
    if value is None or not base:
        return "none"
    r = value / base
    if kind == "load":
        return "low" if r < 0.8 else "ok" if r <= 1.15 else "high" if r <= 1.3 else "alert"
    if kind == "recovery_down":  # resting HR: up is bad
        return "ok" if r <= 1.03 else "high" if r <= 1.07 else "alert"
    return "ok" if r >= 0.93 else "high" if r >= 0.85 else "alert"  # hrv, sleep: down is bad


def _fmt(key: str, v) -> str:
    if v is None:
        return "–"
    _, unit, d, _ = SPEC[key]
    if key in ("time", "sleep"):
        v = v / 3600
    return f"{v:.{d}f}" if not unit else f"{v:.{d}f} {unit}"


def key_metrics(conn, today: dt.date) -> list[dict]:
    """The seven metrics as of the end of `today` (nothing later is read)."""
    act = _fetch(
        conn,
        """SELECT i,
                  coalesce(sum(a.distance_m) FILTER (WHERE a.activity_type = ANY(%(r)s)), 0) / 1000.0 AS run_km,
                  coalesce(sum(a.elev_gain_m) FILTER (WHERE a.activity_type = ANY(%(r)s)), 0) AS climb,
                  coalesce(sum(a.duration_s), 0) AS time,
                  coalesce(sum(a.garmin_training_load), 0) AS load
           FROM generate_series(0, %(w)s - 1) AS i
           LEFT JOIN activities a ON a.local_date > %(t)s - 7 * (i + 1) AND a.local_date <= %(t)s - 7 * i
           GROUP BY i ORDER BY i""",
        {"t": today, "r": list(RUN_TYPES), "w": WEEKS},
    )
    well = _fetch(
        conn,
        """SELECT i, avg(w.resting_hr) AS rhr, avg(w.hrv_overnight_ms) AS hrv, avg(w.sleep_s) AS sleep
           FROM generate_series(0, %(w)s - 1) AS i
           LEFT JOIN daily_wellness w ON w.local_date > %(t)s - 7 * (i + 1) AND w.local_date <= %(t)s - 7 * i
           GROUP BY i ORDER BY i""",
        {"t": today, "w": WEEKS},
    )
    out = []
    for key, (label, unit, _, kind) in SPEC.items():
        rows = act if key in ("run_km", "climb", "time", "load") else well
        series = [None if r[key] is None else float(r[key]) for r in rows][::-1]  # oldest first
        value = series[-1] if series else None
        recent = [v for v in series[-4:] if v is not None]
        base = sum(recent) / len(recent) if recent else None
        status = _status(kind, value, base)
        pct = None if value is None or not base else round(100 * (value / base - 1))
        if value is None:
            tip = f"{label}: no data for the last 7 days before this date."
        else:
            tip = f"{label}, last 7 days: {_fmt(key, value)}. Your 4-week average: {_fmt(key, base)}"
            tip += f" ({pct:+d}%, {STATUS_TEXT.get(status, '')})." if pct is not None else "."
        out.append({**_geometry(series, value, base), "key": key, "label": label, "unit": unit, "kind": kind, "value": value, "base": base,
                    "series": series, "status": status, "pct": pct, "tip": tip,
                    "value_text": _fmt(key, value), "base_text": _fmt(key, base),
                    "series_text": [_fmt(key, v) for v in series]})
    return out


SCALE = 1.5  # the dial and bar run from 0 to 150% of the 4-week norm; the norm marker sits at 2/3


def _geometry(series, value, base) -> dict:
    """Pre-computed drawing numbers so the templates stay free of maths."""
    c = 2 * math.pi * 44
    frac = 0.0 if value is None or not base else min(value / base / SCALE, 1.0)
    a = 2 * math.pi / SCALE  # angle of the 100% marker, clockwise from 12 o'clock
    # tick = x1, x2, y1, y2 of the norm marker
    tick = [60 + r * math.sin(a) for r in (36, 52)], [60 - r * math.cos(a) for r in (36, 52)]
    top = max([v for v in series if v is not None] + ([base] if base else []) + [1e-9])
    bars = []
    for i, v in enumerate(series):
        h = 0 if v is None else 34 * v / top
        bars.append({"x": 2 + i * 14, "h": round(h, 1), "y": round(36 - h, 1), "current": i == len(series) - 1, "missing": v is None})
    return {
        "ring": {"dash": f"{frac * c:.1f} {c:.1f}", "tick": [round(t, 1) for t in (tick[0][0], tick[0][1], tick[1][0], tick[1][1])]},
        "bar": {"fill": round(100 * frac, 1), "norm": round(100 / SCALE, 1)},
        "spark": {"bars": bars, "base_y": None if not base else round(36 - 34 * base / top, 1)},
    }
