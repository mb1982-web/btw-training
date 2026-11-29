# Runbook

## First-time setup on Render

About 20 minutes. You need: the GitHub repo, a Render account with a payment card,
and your Garmin personal API token.

1. Sign in at render.com.
2. Click **New**, then **Blueprint**.
3. Connect GitHub when asked, and give Render access to `btw-training` only.
4. Pick the `btw-training` repo. Render reads `render.yaml` and lists three things:
   `btw-training-web`, `btw-training-sync` and `btw-training-db`.
5. Render asks for the values marked secret:
   - `GARMIN_API_TOKEN`: paste your Garmin personal API key (for both the web service and the sync job). The app exchanges it for a 24-hour access token on each run.
   - `DASHBOARD_PASSWORD_HASH`: leave empty for now; it comes with the login pull request.
6. Check the plans shown: Starter for the web service, Basic for the database,
   region Singapore. Check the monthly total before you confirm (about $15 when this was written).
   Do not choose Free: the free database is deleted after about 30 days.
7. Click **Apply**. The first deploy takes a few minutes.
8. Open the web service's URL and add `/health` to it. You should see `"status": "ok"`.
9. Tell Claude it's live.

## Alerts

Stale-data alerts arrive as GitHub issues, which GitHub emails to the account's
address. Make sure GitHub notifications for `btw-training` are on.

## When something breaks

| Symptom | What to do |
| --- | --- |
| Dashboard shows old data | In Render, open `btw-training-sync`, then **Logs**. A Garmin token error means generating a new token and replacing it in **Environment**. |
| Deploy failed | Render, `btw-training-web`, **Events**: the failed deploy shows its log. The previous version keeps running. |
| Need to undo a change | In GitHub, revert the commit on `main`; Render redeploys automatically. Or, in Render, **Rollback** to an earlier deploy. |

## Never

- Paste tokens or passwords into chat, issues, commits or files.
- Commit FIT files, CSV exports or zips: they're health data.
