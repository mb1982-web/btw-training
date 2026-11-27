# BTR training

Training dashboard and adaptive plan for the BTR Ultra 60K, Saturday 15 May 2027.

It pulls workouts and recovery data from Garmin, compares them with the plan,
and shows plan completion, form (fitness minus fatigue) and readiness.

## How it fits together

- **Garmin Connect**: data source, read with a Garmin personal API key (pull only).
- **Render** (Singapore): the web app, a nightly sync job and a Postgres database.
- **This repo**: the code and the plan file. Every change to the plan is a commit that says why.
- **GitHub Actions**: runs the tests on every change; Render deploys `main` automatically.

## Layout

| Path | What it is |
| --- | --- |
| `plan/btr60k-2027.yaml` | The training plan, the source of truth |
| `config/athlete.yaml` | Heart-rate settings, dated |
| `db/schema.sql` | Database tables (raw, clean, plan, derived) |
| `app/` | Python code: web app, plan loader, Garmin sync |
| `tests/` | Tests run by CI |
| `render.yaml` | Render setup (web service, cron job, database) |
| `docs/runbook.md` | Step-by-step setup and recovery |

## Status

| Part | State |
| --- | --- |
| Plan file, schema, CI, Render config | Done |
| Garmin sync and "Sync now" | Next |
| Training load, fitness, fatigue, form, completion % | Planned |
| Dashboard with login | Planned |
| Backups, stale-data alert, weekly report download | Planned |

## Running tests locally

```
pip install ".[dev]"
pytest
```

Set `DATABASE_URL` to a Postgres database to include the schema test.

## Rules

- Secrets (Garmin token, passwords) live only in Render's environment settings, never in git.
- Health data never goes in git: `.gitignore` blocks FIT, CSV and zip files.
