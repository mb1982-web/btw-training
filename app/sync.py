"""Garmin sync job, run by the Render cron job.

Every run first tests the Garmin connection and prints OK or FAIL. Until the real sync
pull request lands, nothing else is fetched; `--check` skips the placeholder message.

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
    result = check()
    if "--check" not in args:
        print("Garmin sync is not implemented yet; nothing fetched.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
