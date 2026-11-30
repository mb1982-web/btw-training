import datetime as dt
import math

from app import forecast

TODAY = dt.date(2027, 1, 20)


def make_runs(n, pace_min_km=5.5, hr=145):
    out = []
    for i in range(n):
        km = 6 + (i % 5) * 2
        out.append({"date": TODAY - dt.timedelta(days=2 + i), "km": km,
                    "s": pace_min_km * 60 * km * (1 + 0.01 * (i % 3)), "hr": hr + (i % 4) * 3, "up_m": 30.0 + i})
    return out


def test_not_enough_runs_gives_no_targets():
    out = forecast.forecast(make_runs(10), TODAY, 186)
    assert out["targets"] == [] and out["n_runs"] == 10


def test_old_and_short_runs_do_not_count():
    runs = make_runs(20)
    runs.append({"date": TODAY - dt.timedelta(days=200), "km": 10, "s": 3000, "hr": 150, "up_m": 0})
    runs.append({"date": TODAY - dt.timedelta(days=1), "km": 3, "s": 900, "hr": 150, "up_m": 0})
    assert forecast.forecast(runs, TODAY, 186)["n_runs"] == 20


def test_forecast_is_sane_and_ordered():
    out = forecast.forecast(make_runs(30), TODAY, 186)
    t = {x["name"]: x for x in out["targets"]}
    assert set(t) == {"Half marathon", "Marathon", "BTR 60K"}
    assert t["Marathon"]["median_min"] > t["Half marathon"]["median_min"] > 60
    assert t["Marathon"]["low_min"] < t["Marathon"]["median_min"] < t["Marathon"]["high_min"]
    assert t["BTR 60K"]["extrapolated"] and not t["Marathon"]["extrapolated"]
    assert 100 < t["Half marathon"]["median_min"] < 200  # pace near 5.5 min/km at 21 km


def test_same_inputs_same_answer():
    runs = make_runs(30)
    assert forecast.forecast(runs, TODAY, 186) == forecast.forecast(runs, TODAY, 186)


def test_hm_format():
    assert forecast.hm(209.4) == "3:29" and forecast.hm(59.6) == "1:00"
