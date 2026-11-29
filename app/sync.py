"""Garmin sync job, run by the Render cron job.

`python -m app.sync --check` only tests the Garmin connection and prints the result.
Without it the job is still a placeholder until the real sync pull request lands.

GARMIN_API_TOKEN holds the personal API key (not an access token).
"""

import os
import sys

from app import garmin


def check() -> int:
    key = os.environ.get("GARMIN_API_TOKEN", "").strip()
    if not key or key == "placeholder":
        print("FAIL: GARMIN_API_TOKEN is not set to a real Garmin personal API key")
        return 1
    try:
        for line in garmin.check_connection(key):
            print(line)
    except garmin.GarminError as err:
        print(f"FAIL: {err}")
        print("Hint: HTTP 401 or 403 usually means the key is wrong, expired or was deleted.")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--check" in args:
        return check()
    print("Garmin sync is not implemented yet; nothing fetched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
