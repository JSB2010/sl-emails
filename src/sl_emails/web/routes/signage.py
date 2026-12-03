"""Routes for the signage-facing runtime surface."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from flask import Blueprint, Response, jsonify

from ..support import _signage_now, get_emails_store, get_signage_store, serve_signage


blueprint = Blueprint("signage", __name__)


@blueprint.get("/")
def root():
    return Response("OK", status=200, mimetype="text/plain")


@blueprint.get("/signage")
def index():
    return serve_signage()


@blueprint.get("/_health")
@blueprint.get("/healthz")
def healthcheck() -> Response:
    return jsonify({"ok": True})


def completed_today(value: object, now: datetime) -> bool:
    if not isinstance(value, str):
        return False
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return False
    return timestamp.tzinfo is not None and timestamp.astimezone(now.tzinfo).date() == now.date()


@blueprint.get("/healthz/automation")
def automation_health():
    now = _signage_now()
    today = now.date()
    checks = {"signage": "pending", "sunday_draft": "pending"}
    if now.time() >= time(1, 30):
        snapshot = get_signage_store().get_day(today.isoformat())
        metadata = snapshot.metadata if snapshot else {}
        ingest = metadata.get("ingest", {})
        completed = metadata.get("scheduled_refresh_at") or (
            ingest.get("occurred_at") if ingest.get("actor") == "google-apps-script" and ingest.get("status") == "success" else None
        )
        checks["signage"] = "ready" if completed_today(completed, now) else "late"
    if today.weekday() == 6 and now.time() >= time(9, 30):
        next_week = (today + timedelta(days=1)).isoformat()
        week = get_emails_store().get_week(next_week)
        ingest = week.metadata.get("scheduled_ingest", {}) if week else {}
        fresh = ingest.get("actor") == "google-apps-script" and ingest.get("status") == "success" and completed_today(ingest.get("occurred_at"), now)
        checks["sunday_draft"] = "ready" if fresh else "late"
    ok = "late" not in checks.values()
    response = jsonify({"ok": ok, "checks": checks})
    response.headers["Cache-Control"] = "no-store"
    return response, 200 if ok else 503
