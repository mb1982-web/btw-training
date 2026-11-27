# Notes for Claude

- The plan file `plan/btr60k-2027.yaml` is the source of truth. Change it only with the
  athlete's approval, bump `version`, and say why in the commit message.
- Never commit secrets or health data (FIT, CSV, zip exports, wellness numbers).
- Keep pull requests small, one feature each; tests must pass in CI.
- Derived numbers carry a `formula_version`; bump it when a formula changes.
- Activity dates use the local time zone where the workout happened.
- Athlete: Garmin Forerunner 265. Heart-rate settings live in `config/athlete.yaml`.
