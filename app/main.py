"""Web app entry point. The dashboard and login arrive in later pull requests."""

from fastapi import FastAPI

from app.plan import load_plan

app = FastAPI(title="BTR training", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health() -> dict:
    plan = load_plan()
    return {"status": "ok", "plan_version": plan.version}
