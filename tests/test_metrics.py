import datetime as dt
import os

import pytest

from app import db, metrics

DB = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")
ASOF = dt.date(2019, 6, 9)  # far from real data so only the rows below count


def test_status_rules():
    assert metrics._status("load", 20, 30) == "low"
    assert metrics._status("load", 30, 30) == "ok"
    assert metrics._status("load", 37, 30) == "high"
    assert metrics._status("load", 45, 30) == "alert"
    assert metrics._status("recovery_down", 50, 46) == "alert"   # resting HR 8% above norm
    assert metrics._status("recovery_up", 40, 60) == "alert"     # HRV well below norm
    assert metrics._status("load", None, 30) == "none" and metrics._status("load", 5, 0) == "none"


def test_every_metric_has_help_text():
    assert set(metrics.SPEC) <= set(metrics.HELP) and "form" in metrics.HELP
    assert "Garmin" in metrics.HELP["load"] and "do not recompute" in metrics.HELP["load"]


@DB
def test_key_metrics_week_vs_norm_and_no_leak():
    ids = [999200001 + i for i in range(5)]
    with db.connect() as conn:
        db.apply_schema(conn)
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (ids,))
        rows = [(ids[0], ASOF - dt.timedelta(days=1), 20), (ids[1], ASOF - dt.timedelta(days=10), 10),
                (ids[2], ASOF - dt.timedelta(days=20), 10), (ids[3], ASOF - dt.timedelta(days=27), 10),
                (ids[4], ASOF + dt.timedelta(days=1), 90)]  # after the date: must not count
        for gid, day, km in rows:
            conn.execute(
                """INSERT INTO activities (garmin_activity_id, start_time_utc, local_tz, local_date, activity_type,
                       distance_m, duration_s, elev_gain_m, garmin_training_load)
                   VALUES (%s, %s::date, 'Asia/Makassar', %s, 'run', %s, 3600, 50, 100)""",
                (gid, day, day, km * 1000),
            )
        conn.commit()
        try:
            m = {x["key"]: x for x in metrics.key_metrics(conn, ASOF)}
            assert m["run_km"]["value"] == 20.0
            assert m["run_km"]["base"] == pytest.approx((20 + 10 + 10 + 10) / 4)  # 4-week average week
            assert m["run_km"]["status"] == "high" or m["run_km"]["status"] == "alert"
            assert len(m["run_km"]["series"]) == 12 and sum(m["run_km"]["series"]) == 50.0
            assert "no data" in m["rhr"]["tip"] and m["rhr"]["value"] is None
            assert "4-week average" in m["run_km"]["tip"] and m["run_km"]["spark"]["bars"]
        finally:
            conn.execute("DELETE FROM activities WHERE garmin_activity_id = ANY(%s)", (ids,))
            conn.commit()


def test_spark_geometry_and_tiles_split():
    g = metrics._geometry([10.0, 20.0, 30.0], 30.0, 20.0)
    assert len(g["spark"]["bars"]) == 3 and g["spark"]["bars"][-1]["current"]
    assert g["spark"]["bars"][-1]["h"] == 34.0 and g["spark"]["base_y"] is not None
    assert set(metrics.LOAD_KEYS) | set(metrics.PAIR_KEYS) == set(metrics.SPEC)
