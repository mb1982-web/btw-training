-- Database schema for the BTR training app (PostgreSQL 16).
-- Four layers:
--   raw      what Garmin sent, untouched
--   clean    one row per workout or per day, ready to use
--   plan     plan versions and which workout fulfilled which session
--   derived  calculated numbers; safe to delete and recompute from clean + plan
-- Derived tables carry formula_version so a change in a formula never silently
-- changes what old numbers mean.

BEGIN;

-- ---------- raw ----------

CREATE TABLE IF NOT EXISTS sync_runs (
    id               bigserial PRIMARY KEY,
    trigger          text        NOT NULL CHECK (trigger IN ('scheduled', 'manual', 'import')),
    started_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    status           text        NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    records_fetched  integer     NOT NULL DEFAULT 0,
    error            text
);

CREATE TABLE IF NOT EXISTS garmin_raw (
    id              bigserial PRIMARY KEY,
    data_type       text        NOT NULL,          -- e.g. activity, activity_fit, sleep, hrv, daily_summary
    garmin_id       text,
    payload         jsonb,
    fit_file        bytea,
    content_sha256  text        NOT NULL,
    fetched_at      timestamptz NOT NULL DEFAULT now(),
    sync_run_id     bigint      REFERENCES sync_runs (id),
    CHECK (payload IS NOT NULL OR fit_file IS NOT NULL),
    UNIQUE (data_type, content_sha256)
);

-- ---------- clean ----------

CREATE TABLE IF NOT EXISTS activities (
    id                    bigserial PRIMARY KEY,
    garmin_activity_id    bigint      NOT NULL UNIQUE,
    start_time_utc        timestamptz NOT NULL,
    local_tz              text        NOT NULL,     -- IANA zone where the workout happened
    local_date            date        NOT NULL,     -- training day in that zone
    activity_type         text        NOT NULL,     -- run, trail_run, strength, hike, ...
    name                  text,
    duration_s            integer,
    moving_s              integer,
    distance_m            numeric(9,1),
    elev_gain_m           numeric(7,1),
    elev_loss_m           numeric(7,1),
    avg_hr                smallint,
    max_hr                smallint,
    garmin_training_load  numeric(7,1),
    hr_zone_seconds       jsonb,                    -- {"z1": s, ..., "z5": s}
    rpe                   smallint CHECK (rpe BETWEEN 1 AND 10),
    notes                 text,
    raw_id                bigint      REFERENCES garmin_raw (id),
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS activities_local_date_idx ON activities (local_date);

CREATE TABLE IF NOT EXISTS daily_wellness (
    local_date          date PRIMARY KEY,
    resting_hr          smallint,
    hrv_overnight_ms    numeric(5,1),
    hrv_status          text,
    sleep_s             integer,
    sleep_score         smallint,
    training_readiness  smallint,
    body_battery_high   smallint,
    body_battery_low    smallint,
    stress_avg          smallint,
    raw_id              bigint      REFERENCES garmin_raw (id),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS athlete_settings (
    id           serial PRIMARY KEY,
    valid_from   date     NOT NULL UNIQUE,
    max_hr       smallint NOT NULL CHECK (max_hr BETWEEN 100 AND 230),
    resting_hr   smallint NOT NULL CHECK (resting_hr BETWEEN 25 AND 100),
    lthr         smallint CHECK (lthr BETWEEN 100 AND 220),   -- lactate threshold heart rate
    zones_from   text     NOT NULL DEFAULT 'max_hr' CHECK (zones_from IN ('max_hr', 'lthr')),
    zone_bounds  jsonb,
    source       text
);

-- ---------- plan ----------

CREATE TABLE IF NOT EXISTS plan_versions (
    id           serial PRIMARY KEY,
    version      text        NOT NULL UNIQUE,     -- matches "version" in the plan file
    git_commit   text,
    reason       text        NOT NULL,
    race_date    date        NOT NULL,
    is_active    boolean     NOT NULL DEFAULT false,
    imported_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS plan_versions_one_active ON plan_versions (is_active) WHERE is_active;

CREATE TABLE IF NOT EXISTS planned_sessions (
    id               bigserial PRIMARY KEY,
    plan_version_id  integer  NOT NULL REFERENCES plan_versions (id) ON DELETE CASCADE,
    week             smallint NOT NULL,
    phase            text     NOT NULL,
    session_date     date     NOT NULL,
    day              text     NOT NULL CHECK (day IN ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')),
    session_type     text     NOT NULL CHECK (session_type IN ('quality', 'easy', 'long', 'medium', 'gym', 'race', 'rest')),
    target_km        numeric(5,1),
    target_climb_m   integer,
    target_minutes   integer,
    is_key           boolean  NOT NULL DEFAULT false,
    description      text,
    UNIQUE (plan_version_id, session_date, session_type)
);
CREATE INDEX IF NOT EXISTS planned_sessions_date_idx ON planned_sessions (session_date);

CREATE TABLE IF NOT EXISTS session_matches (
    id                  bigserial PRIMARY KEY,
    planned_session_id  bigint      NOT NULL REFERENCES planned_sessions (id) ON DELETE CASCADE,
    activity_id         bigint      NOT NULL REFERENCES activities (id) ON DELETE CASCADE,
    match_method        text        NOT NULL CHECK (match_method IN ('auto', 'manual')),
    completion_pct      numeric(5,1),
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (planned_session_id, activity_id)
);

-- Athlete changes to the calendar. The plan file is never edited for these: an override says
-- "this planned session (original date + type) moved to another day, or was skipped".
-- Keyed by the original date and type so a plan version bump does not lose them.
CREATE TABLE IF NOT EXISTS plan_overrides (
    orig_date     date        NOT NULL,
    session_type  text        NOT NULL,
    action        text        NOT NULL CHECK (action IN ('move', 'skip')),
    new_date      date,
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (orig_date, session_type),
    CHECK ((action = 'move') = (new_date IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS plan_override_log (
    id            bigserial PRIMARY KEY,
    at            timestamptz NOT NULL DEFAULT now(),
    orig_date     date NOT NULL,
    session_type  text NOT NULL,
    action        text NOT NULL CHECK (action IN ('move', 'skip', 'restore')),
    new_date      date
);

-- ---------- derived ----------

CREATE TABLE IF NOT EXISTS daily_load (
    local_date       date        NOT NULL,
    formula_version  text        NOT NULL,
    load             numeric(7,1) NOT NULL,
    fitness          numeric(6,1),          -- 42-day weighted average load
    fatigue          numeric(6,1),          -- 7-day weighted average load
    form             numeric(6,1),          -- fitness minus fatigue
    load_ratio       numeric(4,2),          -- 7-day vs 28-day load
    computed_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (local_date, formula_version)
);

CREATE TABLE IF NOT EXISTS weekly_summary (
    week_start          date        NOT NULL,
    formula_version     text        NOT NULL,
    plan_version_id     integer     REFERENCES plan_versions (id),
    week                smallint,
    planned_km          numeric(6,1),
    actual_km           numeric(6,1),
    planned_climb_m     integer,
    actual_climb_m      integer,
    planned_sessions    smallint,
    done_sessions       smallint,
    key_planned         smallint,
    key_done            smallint,
    completion_pct      numeric(5,1),
    verdict             text CHECK (verdict IN ('green', 'amber', 'red')),
    computed_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (week_start, formula_version)
);

CREATE TABLE IF NOT EXISTS recommendations (
    id                         bigserial PRIMARY KEY,
    week_start                 date        NOT NULL,
    signals                    jsonb       NOT NULL,
    proposal                   text        NOT NULL,
    status                     text        NOT NULL DEFAULT 'proposed'
                                           CHECK (status IN ('proposed', 'accepted', 'rejected')),
    decided_at                 timestamptz,
    resulting_plan_version_id  integer     REFERENCES plan_versions (id),
    created_at                 timestamptz NOT NULL DEFAULT now()
);

COMMIT;


-- ---------- Garmin's own load numbers (from the data export) ----------
ALTER TABLE daily_wellness ADD COLUMN IF NOT EXISTS acute_load      integer;
ALTER TABLE daily_wellness ADD COLUMN IF NOT EXISTS chronic_load    integer;
ALTER TABLE daily_wellness ADD COLUMN IF NOT EXISTS acwr            numeric(4,2);
ALTER TABLE daily_wellness ADD COLUMN IF NOT EXISTS acwr_status     text;
