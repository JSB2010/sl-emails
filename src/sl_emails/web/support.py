"""Shared runtime helpers for the dedicated Flask web package."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from functools import wraps
from typing import Any, Callable
from urllib.parse import quote
from zoneinfo import ZoneInfo

from flask import Response, current_app, jsonify, redirect, request, session, url_for
from google.api_core.exceptions import GoogleAPICallError, RetryError

from sl_emails.config import EMAILS_AUTOMATION_KEY_ENV, SIGNAGE_REFRESH_SECONDS
from sl_emails.config import EMAILS_BOOTSTRAP_ALLOWED_EMAILS_ENV
from sl_emails.config import EMAILS_BOOTSTRAP_NOTIFICATION_EMAILS_ENV
from sl_emails.config import SIGNAGE_ROLLOVER_GRACE_HOURS
from sl_emails.config import SIGNAGE_TIMEZONE
from sl_emails.config import WEB_STATIC_DIR as STATIC_DIR
from sl_emails.config import WEB_TEMPLATES_DIR as TEMPLATE_DIR
from sl_emails.domain.dates import iso_to_date, today_in_timezone
from sl_emails.services.activity_log import FirestoreActivityLogStore
from sl_emails.services.admin_settings import DEFAULT_ALLOWED_ADMIN_EMAILS, FirestoreAdminSettingsStore, normalize_automation_metadata, normalize_email_list
from sl_emails.services.drive_time_cache import DriveTimeCache, FirestoreDriveTimeCache
from sl_emails.services.request_store import FirestoreEventRequestStore
from sl_emails.services.signage_store import FirestoreSignageStore
from sl_emails.services.weekly_store import FirestoreWeeklyEmailStore
from sl_emails.signage.generate_signage import generate_signage_html
from sl_emails.web.request_protection import FirestoreRequestProtector, PublicRequestProtector


def get_emails_store() -> FirestoreWeeklyEmailStore:
    store = current_app.config.get("EMAILS_STORE")
    if store is None:
        store = FirestoreWeeklyEmailStore()
        current_app.config["EMAILS_STORE"] = store
    return store


def get_signage_store() -> FirestoreSignageStore:
    store = current_app.config.get("SIGNAGE_STORE")
    if store is None:
        store = FirestoreSignageStore()
        current_app.config["SIGNAGE_STORE"] = store
    return store


def get_drive_time_cache() -> DriveTimeCache | None:
    if "DRIVE_TIME_CACHE" in current_app.config:
        return current_app.config["DRIVE_TIME_CACHE"]
    store = get_emails_store()
    if isinstance(store, FirestoreWeeklyEmailStore):
        return FirestoreDriveTimeCache(store._get_client)
    return None


def get_settings_store() -> FirestoreAdminSettingsStore:
    store = current_app.config.get("EMAILS_SETTINGS_STORE")
    if store is None:
        store = FirestoreAdminSettingsStore()
        current_app.config["EMAILS_SETTINGS_STORE"] = store
    return store


def get_request_store() -> FirestoreEventRequestStore:
    store = current_app.config.get("EMAILS_REQUEST_STORE")
    if store is None:
        store = FirestoreEventRequestStore()
        current_app.config["EMAILS_REQUEST_STORE"] = store
    return store


def get_activity_store() -> FirestoreActivityLogStore:
    store = current_app.config.get("EMAILS_ACTIVITY_STORE")
    if store is None:
        store = FirestoreActivityLogStore()
        current_app.config["EMAILS_ACTIVITY_STORE"] = store
    return store


def get_request_protector() -> PublicRequestProtector:
    protector = current_app.config.get("EMAILS_REQUEST_PROTECTOR")
    if protector is None:
        if current_app.config.get("TESTING") or _flag_enabled(current_app.config.get("EMAILS_LOCAL_DEV")):
            protector = PublicRequestProtector()
        else:
            protector = FirestoreRequestProtector()
        current_app.config["EMAILS_REQUEST_PROTECTOR"] = protector
    return protector


def bootstrap_admin_emails() -> list[str]:
    raw = current_app.config.get("EMAILS_BOOTSTRAP_ALLOWED_EMAILS") or current_app.config.get(EMAILS_BOOTSTRAP_ALLOWED_EMAILS_ENV) or DEFAULT_ALLOWED_ADMIN_EMAILS
    return normalize_email_list(raw)


def bootstrap_notification_emails() -> list[str]:
    raw = current_app.config.get("EMAILS_BOOTSTRAP_NOTIFICATION_EMAILS") or current_app.config.get(EMAILS_BOOTSTRAP_NOTIFICATION_EMAILS_ENV) or bootstrap_admin_emails()
    return normalize_email_list(raw)


def ensure_admin_settings():
    return get_settings_store().ensure_settings(
        allowed_admin_emails=bootstrap_admin_emails(),
        ops_notification_emails=bootstrap_notification_emails(),
        actor="bootstrap",
    )


def _flag_enabled(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def is_local_dev_or_testing() -> bool:
    return bool(current_app.config.get("TESTING")) or _flag_enabled(current_app.config.get("EMAILS_LOCAL_DEV"))


def _signage_preview_day_id() -> str | None:
    raw_value = str(request.args.get("date") or "").strip()
    if not raw_value:
        return None
    if not is_local_dev_or_testing():
        return None
    iso_to_date(raw_value)
    return raw_value


def _signage_no_store_response(body: str, *, status: int, mimetype: str) -> Response:
    response = Response(body, status=status, mimetype=mimetype)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


def _signage_retry_response(status: int, day_id: str) -> Response:
    return _signage_no_store_response(
        generate_signage_html([], day_id, auto_refresh=True, waiting=True),
        status=status,
        mimetype="text/html",
    )


def _signage_now(now: datetime | None = None) -> datetime:
    timezone = ZoneInfo(SIGNAGE_TIMEZONE)
    return now.astimezone(timezone) if now is not None else datetime.now(timezone)


def _seconds_until_next_signage_midnight(now: datetime | None = None) -> int:
    current = _signage_now(now)
    timezone = current.tzinfo
    next_midnight = datetime.combine(current.date() + timedelta(days=1), time.min, tzinfo=timezone)
    return max(1, int((next_midnight - current).total_seconds()))


def _seconds_until_signage_rollover_deadline(now: datetime | None = None) -> int:
    current = _signage_now(now)
    timezone = current.tzinfo
    rollover_deadline = datetime.combine(current.date(), time(hour=SIGNAGE_ROLLOVER_GRACE_HOURS), tzinfo=timezone)
    return max(1, int((rollover_deadline - current).total_seconds()))


def _signage_rollover_fallback_day_id(day_id: str, now: datetime | None = None) -> str | None:
    current = _signage_now(now)
    if current.date().isoformat() != day_id:
        return None
    if current.hour >= SIGNAGE_ROLLOVER_GRACE_HOURS:
        return None
    return (current.date() - timedelta(days=1)).isoformat()


def _signage_cache_control(preview_day_id: str | None = None, *, fallback_served: bool = False) -> str:
    if preview_day_id is not None:
        return "no-store, max-age=0"
    if fallback_served:
        ttl_seconds = min(SIGNAGE_REFRESH_SECONDS, _seconds_until_signage_rollover_deadline())
        return f"public, max-age={ttl_seconds}, s-maxage={ttl_seconds}"
    ttl_seconds = min(SIGNAGE_REFRESH_SECONDS, _seconds_until_next_signage_midnight())
    return f"public, max-age={ttl_seconds}, s-maxage={ttl_seconds}"


def serve_signage() -> Response:
    try:
        preview_day_id = _signage_preview_day_id()
        day_id = preview_day_id or today_in_timezone(SIGNAGE_TIMEZONE).isoformat()
    except ValueError:
        return _signage_no_store_response("Invalid signage preview date. Use YYYY-MM-DD.", status=400, mimetype="text/plain")
    try:
        day = get_signage_store().get_day(day_id)
    except (RuntimeError, GoogleAPICallError, RetryError) as exc:
        if preview_day_id is not None:
            return _signage_no_store_response(str(exc), status=503, mimetype="text/plain")
        current_app.logger.exception("Could not read the signage snapshot")
        return _signage_retry_response(503, day_id)
    fallback_served = False
    if day is None:
        fallback_day_id = None if preview_day_id is not None else _signage_rollover_fallback_day_id(day_id)
        if fallback_day_id is not None:
            try:
                day = get_signage_store().get_day(fallback_day_id)
            except (RuntimeError, GoogleAPICallError, RetryError):
                current_app.logger.exception("Could not read the previous signage snapshot")
                return _signage_retry_response(503, day_id)
            if day is not None:
                day_id = fallback_day_id
                fallback_served = True
        if day is None:
            if preview_day_id is not None:
                return _signage_no_store_response("Signage snapshot not found.", status=404, mimetype="text/plain")
            return _signage_retry_response(404, day_id)
    response = Response(generate_signage_html(day.poster_events(), day_id, auto_refresh=preview_day_id is None), mimetype="text/html")
    response.headers["Cache-Control"] = _signage_cache_control(preview_day_id, fallback_served=fallback_served)
    return response


def json_error(message: str, status: int = 400, *, extra: dict[str, Any] | None = None) -> tuple[Response, int]:
    payload = {"ok": False, "error": message}
    if extra:
        payload.update(extra)
    return jsonify(payload), status


def _request_next_url() -> str:
    full_path = request.full_path if request.query_string else request.path
    return str(full_path or "/emails").rstrip("?")


def current_user() -> dict[str, Any] | None:
    user = session.get("auth_user")
    return dict(user) if isinstance(user, dict) else None


def current_user_email() -> str:
    user = current_user() or {}
    return str(user.get("email") or "").strip().lower()


def is_authenticated_admin() -> bool:
    email = current_user_email()
    if not email:
        return False
    settings = ensure_admin_settings()
    return email in settings.allowed_admin_emails


def auth_urls() -> dict[str, str]:
    next_url = _request_next_url()
    return {
        "login": f"{url_for('auth.login')}?next={quote(next_url, safe='/?=&-%')}",
        "logout": url_for("auth.logout"),
        "settings": url_for("emails_settings.settings_page"),
    }


def current_public_base_url() -> str:
    configured = str(current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.url_root or "").strip().rstrip("/")


def _unauthorized_response() -> Any:
    login_url = auth_urls()["login"]
    if request.path.startswith("/api/"):
        return json_error("Authentication required", status=401, extra={"login_url": login_url})
    return redirect(login_url)


def _forbidden_response() -> Any:
    denied_url = url_for("auth.access_denied")
    if request.path.startswith("/api/"):
        return json_error("Access denied", status=403, extra={"access_denied_url": denied_url})
    return redirect(denied_url)


def require_emails_admin(view_func: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any):
        if not current_user_email():
            return _unauthorized_response()
        if not is_authenticated_admin():
            return _forbidden_response()
        return view_func(*args, **kwargs)

    return wrapped


def has_valid_automation_key() -> bool:
    configured_key = current_automation_key()
    supplied_key = str(request.headers.get("X-Automation-Key", "")).strip()
    return bool(configured_key and supplied_key == configured_key)


def current_automation_key() -> str:
    try:
        settings = ensure_admin_settings()
        settings_key = normalize_automation_metadata(settings.automation_metadata).get("automation_key", "")
        if settings_key:
            return settings_key
    except Exception:
        current_app.logger.exception("Failed to load DB-backed automation key")
    return str(current_app.config.get("EMAILS_AUTOMATION_KEY") or current_app.config.get(EMAILS_AUTOMATION_KEY_ENV) or "").strip()


def require_emails_operator(view_func: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any):
        if has_valid_automation_key():
            return view_func(*args, **kwargs)
        return require_emails_admin(view_func)(*args, **kwargs)

    return wrapped


def require_automation_key(view_func: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any):
        configured_key = current_automation_key()
        if not configured_key:
            return json_error("Automation key is not configured", status=503)

        if not has_valid_automation_key():
            return json_error("Invalid automation key", status=403)

        return view_func(*args, **kwargs)

    return wrapped


def write_activity(
    *,
    event_type: str,
    status: str,
    actor: str,
    week_id: str = "",
    message: str = "",
    details: dict[str, Any] | None = None,
) -> None:
    try:
        get_activity_store().log(
            event_type=event_type,
            status=status,
            actor=actor,
            week_id=week_id,
            message=message,
            details=details or {},
        )
    except Exception:
        current_app.logger.exception("Failed to write activity log for %s (%s)", event_type, week_id or "global")


def update_week_metadata_safely(week_id: str, metadata: dict[str, Any]):
    try:
        return get_emails_store().update_week_metadata(week_id, metadata)
    except Exception:
        current_app.logger.exception("Failed to update week metadata for %s", week_id)
        return None


def update_signage_metadata_safely(day_id: str, metadata: dict[str, Any]):
    try:
        return get_signage_store().update_day_metadata(day_id, metadata)
    except Exception:
        current_app.logger.exception("Failed to update signage metadata for %s", day_id)
        return None


__all__ = [
    "TEMPLATE_DIR",
    "STATIC_DIR",
    "auth_urls",
    "bootstrap_admin_emails",
    "bootstrap_notification_emails",
    "current_user",
    "current_user_email",
    "current_automation_key",
    "ensure_admin_settings",
    "get_activity_store",
    "get_emails_store",
    "get_request_store",
    "get_request_protector",
    "get_signage_store",
    "get_settings_store",
    "is_authenticated_admin",
    "json_error",
    "has_valid_automation_key",
    "require_automation_key",
    "require_emails_admin",
    "require_emails_operator",
    "serve_signage",
    "update_signage_metadata_safely",
    "update_week_metadata_safely",
    "write_activity",
]
