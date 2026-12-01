"""Web app: dashboard, data analysis, training plan and admin pages.

Every page except /health needs sign-in: Google (see app/auth.py) or, until that is set up, one
shared password (DASHBOARD_PASSWORD). With neither configured the pages refuse to open, so
health data is never served by mistake.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hmac
import os
import threading
from base64 import b64decode
from pathlib import Path
import urllib.parse
from urllib.parse import urlparse

import psycopg
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from app import auth
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app import db, forecast, metrics, stats
from app.plan import load_plan

app = FastAPI(title="BTR training", docs_url=None, redoc_url=None, openapi_url=None)
templates = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent / "templates"),
    autoescape=select_autoescape(["html"]),
)
SYNC_CHOICES = {7: "Last 7 days", 30: "Last 30 days", 365: "Last 365 days (slow: about an hour)"}
_sync_lock = threading.Lock()


# ---------- password gate ----------

def _password() -> str | None:
    value = os.environ.get("DASHBOARD_PASSWORD", "")
    return value if value else None


def _authorised(request: Request, password: str) -> bool:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return False
    try:
        _, _, supplied = b64decode(header[6:]).decode("utf-8").partition(":")
    except Exception:  # noqa: BLE001 - any malformed header is simply "not authorised"
        return False
    return hmac.compare_digest(supplied.encode(), password.encode())


OPEN_PATHS = ("/health", "/login", "/auth/google", "/auth/callback")


def _redirect_uri(request: Request) -> str:
    # Behind Render's proxy the scheme is https; build the address from the Host header.
    return f"https://{request.headers.get('host', '')}/auth/callback" if request.url.hostname not in ("testserver", "localhost") \
        else str(request.base_url) + "auth/callback"


@app.middleware("http")
async def gate(request: Request, call_next):
    path = request.url.path
    if path in OPEN_PATHS:
        return await call_next(request)
    if auth.google_configured():
        if not auth.allowed_emails():
            return PlainTextResponse("Google sign-in is on but ALLOWED_EMAILS is empty, so nobody can enter.", status_code=503)
        if not auth.session_email(request.cookies.get(auth.SESSION_COOKIE)):
            if request.method == "GET":
                return RedirectResponse("/login", status_code=303)
            return PlainTextResponse("Sign in needed", status_code=401)
    else:
        password = _password()
        if password is None:
            return PlainTextResponse(
                "Sign-in is not set up yet.\n"
                "In Render, open the web service > Environment and add DASHBOARD_PASSWORD "
                "(or the Google sign-in settings listed in docs/runbook.md).\n",
                status_code=503,
            )
        if not _authorised(request, password):
            await asyncio.sleep(1)  # slows down password guessing
            return PlainTextResponse(
                "Password needed", status_code=401, headers={"WWW-Authenticate": 'Basic realm="BTR training"'}
            )
    if request.method == "POST":
        origin = request.headers.get("origin") or request.headers.get("referer")
        if not origin or urlparse(origin).netloc != request.headers.get("host"):
            return PlainTextResponse("Cross-site request refused", status_code=403)
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
def login(request: Request, error: str | None = None):
    if not auth.google_configured():
        return RedirectResponse("/", status_code=303)
    return render("login.html", request, error=error)


@app.get("/auth/google")
def auth_google(request: Request):
    if not auth.google_configured():
        return RedirectResponse("/", status_code=303)
    url, state_cookie = auth.login_redirect(_redirect_uri(request))
    resp = RedirectResponse(url, status_code=303)
    resp.set_cookie(auth.STATE_COOKIE, state_cookie, max_age=600, httponly=True, secure=True, samesite="lax")
    return resp


@app.get("/auth/callback")
def auth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    fail = lambda msg, status=303: RedirectResponse("/login?error=" + urllib.parse.quote(msg), status_code=status)  # noqa: E731
    saved = auth.unsign(request.cookies.get(auth.STATE_COOKIE))
    if error or not code or not saved or not hmac.compare_digest(saved["state"], state):
        return fail("Sign-in was cancelled or expired. Try again.")
    try:
        email = auth.verified_email(auth.exchange_code(code, _redirect_uri(request)), saved["nonce"])
    except auth.AuthError as err:
        return fail(str(err))
    if email not in auth.allowed_emails():
        return fail("That Google account is not allowed here.")
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(auth.SESSION_COOKIE, auth.sign({"email": email}, auth.SESSION_DAYS * 86400),
                    max_age=auth.SESSION_DAYS * 86400, httponly=True, secure=True, samesite="lax")
    resp.delete_cookie(auth.STATE_COOKIE)
    return resp


@app.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.SESSION_COOKIE)
    return resp


# ---------- helpers ----------

def render(name: str, request: Request, status: int = 200, **ctx) -> HTMLResponse:
    plan = ctx.pop("plan", None) or load_plan()
    html = templates.get_template(name).render(
        page=name.removesuffix(".html"), plan=plan, path=request.url.path,
        formula_version=stats.FORMULA_VERSION, fmt_hours=stats.fmt_hours, one_day=dt.timedelta(days=1),
        signed_in=auth.google_configured() and bool(auth.session_email(request.cookies.get(auth.SESSION_COOKIE))), **ctx,
    )
    return HTMLResponse(html, status_code=status)


def db_page(name: str, request: Request, build):
    """Open the database, build the template context, and show a plain error page if it fails."""
    plan = load_plan()
    today = stats.today_local(plan)
    try:
        with db.connect() as conn:
            ctx = build(plan, conn, today)
    except (psycopg.Error, KeyError) as err:
        return render("error.html", request, status=503, plan=plan, message=f"{type(err).__name__}: {err}"[:300])
    return render(name, request, plan=plan, today=today, **ctx)


STYLES = ("rings", "bars", "spark")


def pick_style(request: Request) -> str:
    v = request.query_params.get("style")
    return v if v in STYLES else "rings"


def goal_race(plan) -> dict:
    return {"name": plan.race_name, "km": plan.race_km, "climb_m": plan.race_climb_m}


def max_hr_setting() -> float:
    """Latest max HR from config/athlete.yaml (never hard-coded here)."""
    import yaml
    cfg = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "athlete.yaml").read_text())
    return float(sorted(cfg["settings"], key=lambda e: str(e["valid_from"]))[-1]["max_hr"])


def load_races() -> list[dict]:
    import yaml
    cfg = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "races.yaml").read_text())
    races = sorted(cfg["races"], key=lambda r: r["date"])
    return [{**r, "week_before": (r["date"] - dt.timedelta(days=7)).isoformat()} for r in races]


def parse_asof(value: str | None, today: dt.date) -> dt.date | None:
    """A past date for the 'as of' view; anything else (blank, junk, today or later) means the live view."""
    try:
        d = dt.date.fromisoformat(value or "")
    except ValueError:
        return None
    return d if dt.date(2021, 1, 1) <= d < today else None


# ---------- pages ----------

@app.get("/health")
def health() -> dict:
    plan = load_plan()
    return {"status": "ok", "plan_version": plan.version}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    plan0 = load_plan()
    asof = parse_asof(request.query_params.get("asof"), stats.today_local(plan0))
    if asof:
        return asof_dashboard(request, asof)

    def build(plan, conn, today):
        days_to_race = (plan.race_date - today).days
        ov = stats.load_overrides(conn)
        next7 = stats.upcoming(plan, today, 7, ov)
        stats.mark_done_today(conn, next7, today)
        return {
            "days_to_race": days_to_race,
            "week": stats.week_summary(plan, conn, today, ov),
            "progress": stats.plan_progress(plan, conn, today, ov),
            "health": stats.health_summary(conn, today),
            "counts": stats.activity_counts(conn, today),
            "form": forecast.forecast(forecast.load_runs(conn), today, max_hr_setting(), goal_race(plan)),
            "hm": forecast.hm,
            "metrics": metrics.key_metrics(conn, today), "helps": metrics.HELP, "style": pick_style(request),
            "query": "", "last3": stats.last_days(plan, conn, today, ov),
            "races": load_races(),
            "sync": stats.sync_state(conn),
            "next7": next7,
            "date_options": _date_options(today),
            "msg": request.query_params.get("msg"),
        }
    return db_page("dashboard.html", request, build)


def asof_dashboard(request: Request, asof: dt.date):
    """Read-only dashboard as it would have looked on `asof`: nothing dated later is used."""
    def build(plan, conn, today):
        view = stats.asof_view(conn, asof)
        # forecast uses runs strictly before its date argument, so pass the day after
        form = forecast.forecast(forecast.load_runs(conn), asof + dt.timedelta(days=1), max_hr_setting(), goal_race(plan))
        races = load_races()
        race = next((r for r in races if 0 <= (r["date"] - asof).days <= 30), None)
        result = stats.race_result(conn, race["result_activity"]) if race else None
        return {"asof": asof, "view": view, "form": form, "helps": metrics.HELP, "style": pick_style(request),
                "metrics": metrics.key_metrics(conn, asof), "query": f"asof={asof.isoformat()}&", "hm": forecast.hm, "races": races, "race": race,
                "race_result": result, "days_to_race": (race["date"] - asof).days if race else None,
                "msg": request.query_params.get("msg")}
    return db_page("asof.html", request, build)


@app.get("/analysis", response_class=HTMLResponse)
def analysis(request: Request):
    def build(plan, conn, today):
        activities = stats._fetch(
            conn,
            """SELECT local_date, activity_type, name, distance_m, duration_s, elev_gain_m, avg_hr, max_hr,
                      garmin_training_load, rpe FROM activities ORDER BY start_time_utc DESC LIMIT 1000""",
        )
        wellness = stats._fetch(conn, "SELECT * FROM daily_wellness ORDER BY local_date DESC LIMIT 400")
        return {"activities": activities, "wellness": wellness,
                "counts": stats.activity_counts(conn, today)}
    return db_page("analysis.html", request, build)


@app.get("/plan", response_class=HTMLResponse)
def plan_page(request: Request):
    def build(plan, conn, today):
        ov = stats.load_overrides(conn)
        effs = stats.effective(plan, ov)
        changes = sorted(ov.items(), key=lambda kv: kv[0])
        return {"actuals": stats.weekly_actuals(plan, conn), "current": plan.week_for(today),
                "weekly_km": {w.week: stats.week_km(plan, effs, w.start) for w in plan.weeks},
                "original_km": {w.week: plan.weekly_run_km(w.week) for w in plan.weeks},
                "changes": changes, "msg": request.query_params.get("msg")}
    return db_page("plan.html", request, build)


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request):
    def build(plan, conn, today):
        raw = stats._fetch(conn, "SELECT data_type, count(*) AS n, max(fetched_at) AS latest FROM garmin_raw GROUP BY 1 ORDER BY 1")
        return {
            "sync": stats.sync_state(conn), "raw": raw, "choices": SYNC_CHOICES,
            "garmin_key_set": bool(os.environ.get("GARMIN_API_TOKEN", "").strip() not in ("", "placeholder")),
            "msg": request.query_params.get("msg"),
        }
    return db_page("admin.html", request, build)


# ---------- Garmin export upload ----------

@app.post("/import")
async def import_export(request: Request, file: UploadFile = File(...)):
    from app import garmin_export
    data = await file.read(garmin_export.MAX_ZIP_BYTES + 1)
    if len(data) > garmin_export.MAX_ZIP_BYTES:
        return RedirectResponse("/admin?msg=That+zip+is+over+200+MB.+Zip+only+the+JSON+files+listed+here.", status_code=303)

    def work():
        with db.connect() as conn:
            return garmin_export.run_import(conn, data)
    try:
        counts = await asyncio.get_running_loop().run_in_executor(None, work)
    except Exception as err:  # noqa: BLE001
        return RedirectResponse(f"/admin?msg={urllib.parse.quote('Import failed: ' + type(err).__name__)}", status_code=303)
    msg = (f"Imported: {counts['activities_added']} new activities of {counts['activities_in_export']} in the export, "
           f"{counts['days']} days of health data.")
    return RedirectResponse(f"/admin?msg={urllib.parse.quote(msg)}", status_code=303)


# ---------- moving and skipping sessions ----------

def _date_options(today: dt.date) -> list[tuple[str, str]]:
    return [((d := today + dt.timedelta(days=i)).isoformat(), d.strftime("%a %d %b")) for i in range(-7, 15)]


@app.post("/plan/change")
def plan_change(request: Request, action: str = Form(...), orig_date: str = Form(...), stype: str = Form(...),
                new_date: str = Form(""), back: str = Form("/")):
    back = back if back in ("/", "/plan") else "/"
    plan = load_plan()
    today = stats.today_local(plan)
    try:
        orig = dt.date.fromisoformat(orig_date)
        new = dt.date.fromisoformat(new_date) if new_date else None
    except ValueError:
        return RedirectResponse(f"{back}?msg=Bad+date", status_code=303)
    problem = stats.validate_change(plan, today, orig, stype, action, new)
    if problem:
        return RedirectResponse(f"{back}?msg={urllib.parse.quote(problem)}", status_code=303)
    try:
        with db.connect() as conn:
            if action == "restore":
                conn.execute("DELETE FROM plan_overrides WHERE orig_date = %s AND session_type = %s", (orig, stype))
            else:
                conn.execute(
                    """INSERT INTO plan_overrides (orig_date, session_type, action, new_date) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (orig_date, session_type) DO UPDATE
                       SET action = EXCLUDED.action, new_date = EXCLUDED.new_date, updated_at = now()""",
                    (orig, stype, action, new if action == "move" else None),
                )
            conn.execute(
                "INSERT INTO plan_override_log (orig_date, session_type, action, new_date) VALUES (%s, %s, %s, %s)",
                (orig, stype, action, new if action == "move" else None),
            )
            conn.commit()
    except psycopg.Error:
        return RedirectResponse(f"{back}?msg=Database+not+reachable", status_code=303)
    done = {"move": "Session+moved", "skip": "Session+skipped", "restore": "Session+restored"}[action]
    return RedirectResponse(f"{back}?msg={done}", status_code=303)


# ---------- sync button ----------

def _run_sync_in_background(days: int) -> None:
    from app import sync

    try:
        sync.run_sync(days=days, trigger="manual")
    finally:
        _sync_lock.release()


@app.post("/sync")
def sync_now(request: Request, days: int = Form(7), back: str = Form("/")):
    back = back if back in ("/", "/admin") else "/"
    if days not in SYNC_CHOICES:
        return RedirectResponse(f"{back}?msg=Unknown+sync+size", status_code=303)
    try:
        with db.connect() as conn:
            if stats.sync_state(conn)["running"]:
                return RedirectResponse(f"{back}?msg=A+sync+is+already+running", status_code=303)
    except psycopg.Error:
        return RedirectResponse(f"{back}?msg=Database+not+reachable", status_code=303)
    if not _sync_lock.acquire(blocking=False):
        return RedirectResponse(f"{back}?msg=A+sync+is+already+running", status_code=303)
    threading.Thread(target=_run_sync_in_background, args=(days,), daemon=True).start()
    return RedirectResponse(f"{back}?msg=Sync+started", status_code=303)
