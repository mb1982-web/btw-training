# Runbook

## First-time setup on Render

About 20 minutes. You need: the GitHub repo, a Render account with a payment card,
and your Garmin personal API token.

1. Sign in at render.com.
2. Click **New**, then **Blueprint**.
3. Connect GitHub when asked, and give Render access to `btw-training` only.
4. Pick the `btw-training` repo. Render reads `render.yaml` and lists three things:
   `btw-training-web`, `btw-training-sync` and `btw-training-db`.
5. Give the Blueprint a name (e.g. `btw-training`). Render then asks for one secret value,
   `GARMIN_API_TOKEN`. It's asked for twice, once for the web service and once for the sync job;
   paste the same token in both.
6. Check the plans shown: Starter for the web service, Basic for the database,
   region Singapore. Check the monthly total before you confirm (about $15 when this was written).
   Do not choose Free: the free database is deleted after about 30 days.
7. Click the button at the bottom of the page (**Deploy Blueprint** or **Apply**) and stay on the
   page until it shows the services being created. Leaving before clicking it creates nothing.
   The first deploy takes a few minutes.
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

## Website password

Every page except `/health` asks for one shared password. Until `DASHBOARD_PASSWORD` is set
on the web service, the pages answer "password not set" and show no data.

1. Render dashboard > `btw-training-web` > Environment > Add Environment Variable.
2. Key `DASHBOARD_PASSWORD`, value a long passphrase (a password manager's generated one is best).
3. Save. Render redeploys in about a minute.
4. Open the site; the browser asks for a name and password. Type anything as the name and the passphrase as the password.

Changing it later is the same steps. It is never stored in git.

## Sync button

The Sync button on the dashboard and Admin page runs the same sync as the nightly job inside the
web service. "Last 365 days" takes about an hour; leave the page and check Admin later. If a deploy
happens during a sync, the run is cut off; press Sync again.
