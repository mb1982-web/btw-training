"""Garmin sync job, run by the Render cron job.

Placeholder until the Garmin sync pull request lands: it only reports that it ran,
so the cron job can be set up and checked before real syncing starts.
"""


def main() -> int:
    print("Garmin sync is not implemented yet; nothing fetched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
