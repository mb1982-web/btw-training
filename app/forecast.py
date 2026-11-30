"""Race-time forecast from recent training runs ("form check").

Fits log(pace) = a + b*(avg HR / max HR) + c*log(km) + d*(climb m per km / 10) to the
athlete's runs of 5 km or more in the last 90 days, then predicts pace at an assumed
race effort (share of max HR) and distance. A bootstrap of the runs plus the residual
spread gives an 80 % range.

Checked against four past races (Abu Dhabi half 2022 and marathon 2023, Nieporet 70.3
and Nice Ironman run legs): forecasts came out 3-10 % slower than the real times, all
four inside the 80 % range. That is four races and the effort shares were chosen after
seeing the results, so treat the ranges as indicative. No sleep or HRV is used.
"""

from __future__ import annotations

import datetime as dt
import math
import random

FORMULA_VERSION = "forecast-1"
WINDOW_DAYS = 90
MIN_RUNS = 15
MIN_KM = 5.0
BOOTSTRAPS = 300

# name: (distance km, climb m per km, share of max HR held, fatigue factor on pace)
TARGETS = {
    "Half marathon": (21.1, 5.0, 0.90, 1.00),
    "Marathon": (42.2, 5.0, 0.85, 1.00),
    "BTR 60K": (61.3, 62.3, 0.72, 1.00),
}
EXTRAPOLATED = {"BTR 60K"}  # far beyond the 42 km / flat-road data the model was checked on


def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            return None
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [m[i][n] / m[i][i] for i in range(n)]


def _lstsq(rows: list[list[float]], y: list[float]) -> list[float] | None:
    k = len(rows[0])
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    xty = [sum(r[i] * v for r, v in zip(rows, y)) for i in range(k)]
    return _solve(xtx, xty)


def _features(run: dict, max_hr: float) -> list[float]:
    km = run["km"]
    return [1.0, run["hr"] / max_hr, math.log(km), run["up_m"] / km / 10]


def usable_runs(runs: list[dict], today: dt.date) -> list[dict]:
    start = today - dt.timedelta(days=WINDOW_DAYS)
    return [r for r in runs if start <= r["date"] < today and r["km"] >= MIN_KM and r["hr"] and r["s"] > 0]


def forecast(runs: list[dict], today: dt.date, max_hr: float, seed: int = 1) -> dict:
    """runs: dicts with date, km, s (seconds), hr (average), up_m (climb in metres)."""
    use = usable_runs(runs, today)
    out = {"formula_version": FORMULA_VERSION, "n_runs": len(use), "min_runs": MIN_RUNS, "targets": []}
    if len(use) < MIN_RUNS:
        return out
    x = [_features(r, max_hr) for r in use]
    y = [math.log(r["s"] / r["km"]) for r in use]
    beta = _lstsq(x, y)
    if beta is None:
        return out
    resid = [yi - sum(b * f for b, f in zip(beta, xi)) for xi, yi in zip(x, y)]
    sd = math.sqrt(sum(e * e for e in resid) / max(len(use) - 4, 1))
    rng = random.Random(seed)
    boots = []
    for _ in range(BOOTSTRAPS):
        idx = [rng.randrange(len(use)) for _ in use]
        bb = _lstsq([x[i] for i in idx], [y[i] for i in idx])
        if bb:
            boots.append(bb)
    for name, (km, climb, share, fatigue) in TARGETS.items():
        point = [1.0, share, math.log(km), climb / 10]
        sims = sorted(
            math.exp(sum(b * f for b, f in zip(bb, point)) + rng.gauss(0, sd)) * fatigue * km / 60
            for bb in boots
        )
        if not sims:
            continue
        q = lambda p: sims[min(int(p * len(sims)), len(sims) - 1)]  # noqa: E731
        out["targets"].append({"name": name, "km": km, "median_min": q(0.5), "low_min": q(0.1), "high_min": q(0.9),
                               "extrapolated": name in EXTRAPOLATED})
    return out


def hm(minutes: float) -> str:
    m = int(round(minutes))
    return f"{m // 60}:{m % 60:02d}"


def load_runs(conn) -> list[dict]:
    rows = conn.execute(
        """SELECT local_date, distance_m, duration_s, avg_hr, coalesce(elev_gain_m, 0)
           FROM activities WHERE activity_type IN ('run', 'trail_run')
             AND distance_m >= 3000 AND duration_s > 0 AND avg_hr IS NOT NULL"""
    ).fetchall()
    return [{"date": d, "km": float(m) / 1000, "s": s, "hr": h, "up_m": float(u)} for d, m, s, h, u in rows]
