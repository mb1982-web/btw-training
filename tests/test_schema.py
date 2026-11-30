import os

import pytest

EXPECTED_TABLES = {
    "sync_runs", "garmin_raw", "activities", "daily_wellness", "athlete_settings",
    "plan_versions", "planned_sessions", "session_matches",
    "daily_load", "weekly_summary", "recommendations", "plan_overrides", "plan_override_log",
}

pytestmark = pytest.mark.skipif(
    "DATABASE_URL" not in os.environ, reason="needs a Postgres database (DATABASE_URL)"
)


def test_schema_applies_twice_and_creates_all_tables():
    from app.db import apply_schema, connect

    with connect() as conn:
        apply_schema(conn)
        apply_schema(conn)  # must be safe to re-run on every deploy
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchall()
    assert EXPECTED_TABLES <= {r[0] for r in rows}
