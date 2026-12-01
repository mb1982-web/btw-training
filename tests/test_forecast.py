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


GOAL = {"name": "BTR 60K", "km": 61.3, "climb_m": 3800}


def test_forecast_is_sane_and_ordered():
    out = forecast.forecast(make_runs(30), TODAY, 186, GOAL)
    t = {x["name"]: x for x in out["targets"]}
    assert set(t) == {"Half marathon", "Marathon", "BTR 60K"}
    assert t["Marathon"]["median_min"] > t["Half marathon"]["median_min"] > 60
    assert t["Marathon"]["low_min"] < t["Marathon"]["median_min"] < t["Marathon"]["high_min"]
    assert t["BTR 60K"]["extrapolated"] and not t["Marathon"]["extrapolated"]
    assert 100 < t["Half marathon"]["median_min"] < 200  # pace near 5.5 min/km at 21 km


def test_goal_race_is_ultra_sized_not_a_flat_extrapolation():
    """A runner at ~5:30/km should not be forecast 6-7 h for 61 km with 3,800 m of climbing."""
    t = {x["name"]: x for x in forecast.forecast(make_runs(30), TODAY, 186, GOAL)["targets"]}
    marathon, goal = t["Marathon"]["median_min"], t["BTR 60K"]["median_min"]
    assert goal > 1.5 * marathon + 3800 / 100 * forecast.CLIMB_MIN_PER_100M * 0.8  # distance fade plus climb
    assert goal > 8 * 60
    assert t["BTR 60K"]["high_min"] - t["BTR 60K"]["low_min"] > t["Marathon"]["high_min"] - t["Marathon"]["low_min"]


def test_no_goal_means_road_targets_only():
    names = [x["name"] for x in forecast.forecast(make_runs(30), TODAY, 186)["targets"]]
    assert names == ["Half marathon", "Marathon"]


def test_same_inputs_same_answer():
    runs = make_runs(30)
    assert forecast.forecast(runs, TODAY, 186, GOAL) == forecast.forecast(runs, TODAY, 186, GOAL)


def test_hm_format():
    assert forecast.hm(209.4) == "3:29" and forecast.hm(59.6) == "1:00"
