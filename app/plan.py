"""Load and check the training plan file.

The plan file in plan/ is the source of truth. This module turns it into a flat
list of sessions and checks that it is internally consistent.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import yaml

PLAN_DIR = Path(__file__).resolve().parent.parent / "plan"
DEFAULT_PLAN = PLAN_DIR / "btr60k-2027.yaml"

DAY_OFFSET = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
# Default session type for each running day, and whether it is a key session.
RUN_DAYS = {
    "tue": ("quality", True),
    "thu": ("easy", False),
    "sat": ("long", True),
    "sun": ("medium", False),
}
RUN_TYPES = {"quality", "easy", "long", "medium", "race"}


class PlanError(ValueError):
    """The plan file is inconsistent."""


@dataclass(frozen=True)
class Session:
    week: int
    phase: str
    date: dt.date
    day: str
    session_type: str
    target_km: float | None
    target_climb_m: int | None
    is_key: bool
    description: str | None

    @property
    def is_run(self) -> bool:
        return self.session_type in RUN_TYPES


@dataclass(frozen=True)
class Week:
    week: int
    start: dt.date
    phase: str
    climb_m: int
    gym_sessions: int
    cutback: bool
    focus: str
    sessions: tuple[Session, ...]


@dataclass(frozen=True)
class Plan:
    version: str
    race_name: str
    race_date: dt.date
    goal_time: dt.timedelta
    plan_start: dt.date
    timezone: str
    weeks: tuple[Week, ...]
    race_km: float = 0.0
    race_climb_m: float = 0.0
    cutoff_hours: float = 0.0

    def sessions(self) -> list[Session]:
        return [s for w in self.weeks for s in w.sessions]

    def weekly_run_km(self, week: int) -> float:
        """Planned running km for a week, excluding the goal race itself."""
        w = self.weeks[week - 1]
        return round(
            sum(s.target_km or 0 for s in w.sessions if s.is_run and s.date != self.race_date), 1
        )

    def week_for(self, day: dt.date) -> Week | None:
        for w in self.weeks:
            if w.start <= day < w.start + dt.timedelta(days=7):
                return w
        return None


def _build_week(raw: dict) -> Week:
    start = raw["start"]
    sessions: list[Session] = []
    for day, (default_type, default_key) in RUN_DAYS.items():
        spec = raw.get(day)
        if spec is None:
            continue
        session_type = spec.get("type", default_type)
        is_key = default_key or session_type == "race"
        if session_type == "rest":
            is_key = False
        sessions.append(
            Session(
                week=raw["week"],
                phase=raw["phase"],
                date=start + dt.timedelta(days=DAY_OFFSET[day]),
                day=day,
                session_type=session_type,
                target_km=spec.get("km"),
                target_climb_m=spec.get("climb_m"),
                is_key=is_key,
                description=spec.get("note"),
            )
        )
    gym_days = ["wed", "fri"][: raw.get("gym_sessions", 2)]
    for day in gym_days:
        sessions.append(
            Session(
                week=raw["week"],
                phase=raw["phase"],
                date=start + dt.timedelta(days=DAY_OFFSET[day]),
                day=day,
                session_type="gym",
                target_km=None,
                target_climb_m=None,
                is_key=False,
                description=raw.get("gym_note"),
            )
        )
    sessions.sort(key=lambda s: s.date)
    return Week(
        week=raw["week"],
        start=start,
        phase=raw["phase"],
        climb_m=raw["climb_m"],
        gym_sessions=raw.get("gym_sessions", 2),
        cutback=raw.get("cutback", False),
        focus=raw.get("focus", ""),
        sessions=tuple(sessions),
    )


def _parse_hm(text: str) -> dt.timedelta:
    hours, minutes = (int(x) for x in str(text).split(":"))
    return dt.timedelta(hours=hours, minutes=minutes)


def load_plan(path: Path = DEFAULT_PLAN) -> Plan:
    data = yaml.safe_load(path.read_text())
    plan = Plan(
        version=str(data["version"]),
        race_name=data["race"]["name"],
        race_date=data["race"]["date"],
        goal_time=_parse_hm(data["race"]["goal_time"]),
        plan_start=data["plan_start"],
        timezone=data["timezone"],
        weeks=tuple(_build_week(w) for w in data["weeks"]),
        race_km=float(data["race"].get("distance_km", 0)),
        race_climb_m=float(data["race"].get("climb_m", 0)),
        cutoff_hours=float(data["race"].get("cutoff_hours", 0)),
    )
    validate(plan, set(data["phases"]))
    return plan


def validate(plan: Plan, phases: set[str]) -> None:
    if plan.plan_start.weekday() != 0:
        raise PlanError("plan_start must be a Monday")
    if plan.race_date.weekday() != 5:
        raise PlanError("race date must be a Saturday")
    for i, w in enumerate(plan.weeks, start=1):
        if w.week != i:
            raise PlanError(f"week {w.week} is out of order; expected {i}")
        expected = plan.plan_start + dt.timedelta(weeks=i - 1)
        if w.start != expected:
            raise PlanError(f"week {i} starts {w.start}, expected {expected}")
        if w.phase not in phases:
            raise PlanError(f"week {i} has unknown phase {w.phase!r}")
    last = plan.weeks[-1]
    if not last.start <= plan.race_date < last.start + dt.timedelta(days=7):
        raise PlanError("race date must fall in the last week")
    race_sessions = [s for s in plan.sessions() if s.date == plan.race_date]
    if not any(s.session_type == "race" for s in race_sessions):
        raise PlanError("the race date has no race session")
