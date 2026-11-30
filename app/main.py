"""Web app: dashboard, data analysis, training plan and admin pages.

Every page except /health sits behind one shared password (DASHBOARD_PASSWORD, set in the
Render dashboard, never in git). Without that variable the pages refuse to open, so health
data is never served by mistake.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hmac
import os
import threading
from base64 import b64decode
from pathlib import Path
from urllib.parse import urlparse

import psycopg
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app import db, stats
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


@app.middleware("http")
async def gate(request: Request, call_next):
    if request.url.path == "/health":
        return await call_next(request)
    password = _password()
    if password is None:
        return PlainTextResponse(
            "The password for this site is not set yet.\n"
            "In Render, open the web service > Environment, add DASHBOARD_PASSWORD, and save.\n",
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


# ---------- helpers ----------

def render(name: str, request: Request, status: int = 200, **ctx) -> HTMLResponse:
    plan = ctx.pop("plan", None) or load_plan()
    html = templates.get_template(name).render(
        page=name.removesuffix(".html"), plan=plan, path=request.url.path,
        formula_version=stats.FORMULA_VERSION, fmt_hours=stats.fmt_hours, **ctx,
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


# ---------- pages ----------

@app.get("/health")
def health() -> dict:
    plan = load_plan()
    return {"status": "ok", "plan_version": plan.version}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    def build(plan, conn, today):
        days_to_race = (plan.race_date - today).days
        return {
            "days_to_race": days_to_race,
            "week": stats.week_summary(plan, conn, today),
            "progress": stats.plan_progress(plan, conn, today),
            "health": stats.health_summary(conn, today),
            "counts": stats.activity_counts(conn, today),
            "sync": stats.sync_state(conn),
            "next7": stats.upcoming(plan, today, 7),
            "msg": request.query_params.get("msg"),
        }
    return db_page("dashboard.html", request, build)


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
        return {"actuals": stats.weekly_actuals(plan, conn), "current": plan.week_for(today),
                "weekly_km": {w.week: plan.weekly_run_km(w.week) for w in plan.weeks}}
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
