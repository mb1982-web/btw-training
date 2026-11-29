import datetime as dt

from app.plan import load_plan

# Weekly running km as published in the training plan doc and its chart,
# with weeks 1-8 as revised on 28 Nov 2026. Week 24 excludes the race itself.
PUBLISHED_WEEKLY_KM = [23, 23, 27, 20, 29, 33, 36, 27, 41, 46, 51, 38,
                       57, 60, 50, 44, 62, 68, 70, 46, 66, 46, 32, 9]


def test_plan_loads_and_has_24_weeks():
    plan = load_plan()
    assert len(plan.weeks) == 24
    assert plan.plan_start == dt.date(2026, 11, 30)
    assert plan.race_date == dt.date(2027, 5, 15)


def test_weekly_km_matches_published_plan():
    plan = load_plan()
    assert [plan.weekly_run_km(w) for w in range(1, 25)] == PUBLISHED_WEEKLY_KM


def test_peak_week_is_19():
    plan = load_plan()
    km = [plan.weekly_run_km(w) for w in range(1, 25)]
    assert km.index(max(km)) + 1 == 19
    assert max(w.climb_m for w in plan.weeks) == plan.weeks[18].climb_m == 3200


def test_session_climb_never_exceeds_week_climb():
    plan = load_plan()
    for w in plan.weeks:
        if w.week == 24:
            continue  # race climb is outside the week's training target
        assert sum(s.target_climb_m or 0 for s in w.sessions) <= w.climb_m, w.week


def test_key_sessions_and_gym():
    plan = load_plan()
    week1 = plan.weeks[0]
    types = {s.day: s.session_type for s in week1.sessions}
    assert types == {"tue": "quality", "wed": "gym", "thu": "easy",
                     "fri": "gym", "sat": "long", "sun": "easy"}  # Sunday recovery in weeks 1-8
    week9 = {s.day: s.session_type for s in plan.weeks[8].sessions}
    assert week9["sun"] == "medium"
    assert {s.day for s in week1.sessions if s.is_key} == {"tue", "sat"}
    assert not any(s.session_type == "gym" for s in plan.weeks[22].sessions)


def test_race_session():
    plan = load_plan()
    race = [s for s in plan.sessions() if s.date == plan.race_date]
    assert len(race) == 1
    assert race[0].session_type == "race" and race[0].is_key


def test_goal_time():
    plan = load_plan()
    assert plan.goal_time == dt.timedelta(hours=13)
    # 13 h leaves a 6 h buffer to the 19 h cut-off
    assert dt.timedelta(hours=19) - plan.goal_time == dt.timedelta(hours=6)
