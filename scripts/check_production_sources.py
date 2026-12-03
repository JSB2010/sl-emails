"""Verify draft ingest and both audience renders from the deployed runtime."""

from datetime import datetime, timedelta
import json
import os
from zoneinfo import ZoneInfo

import google.auth
from google.auth.transport.requests import AuthorizedSession
import requests

from sl_emails.config import SIGNAGE_TIMEZONE


def main() -> None:
    today = datetime.now(ZoneInfo(SIGNAGE_TIMEZONE)).date()
    next_monday = today + timedelta(days=7 - today.weekday())
    project = os.environ["GCP_PROJECT_ID"]
    base_url = os.environ["CLOUD_RUN_URL"].rstrip("/")
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    with AuthorizedSession(credentials) as session:
        settings = session.get(
            f"https://firestore.googleapis.com/v1/projects/{project}/databases/(default)/documents/emailAdminSettings/sportsEmails",
            params={"mask.fieldPaths": "automation_metadata.automation_key"},
            timeout=15,
        )
    if not settings.ok and settings.status_code != 404:
        settings.raise_for_status()
    metadata = settings.json().get("fields", {}).get("automation_metadata", {}).get("mapValue", {}) if settings.ok else {}
    key = metadata.get("fields", {}).get("automation_key", {}).get("stringValue", "") or os.environ.get("EMAILS_AUTOMATION_KEY", "")
    if not key:
        raise SystemExit("The automation key is unavailable for the production source check.")

    response = requests.get(
        f"{base_url}/api/emails/automation/weeks/{next_monday}/source-check",
        headers={"X-Automation-Key": key},
        timeout=120,
    )
    if not response.ok:
        try:
            message = response.json().get("error", "")
        except ValueError:
            message = ""
        raise SystemExit(f"Production source check returned HTTP {response.status_code}. {message}")
    result = response.json()
    if (not result.get("ok") or set(result.get("audience_occurrences", {})) != {"middle-school", "upper-school"}
            or {source["source"] for source in result.get("source_health", []) if source["ok"]} != {"athletics", "arts"}):
        raise SystemExit("The production source check did not verify both sources and audiences.")
    print(json.dumps({
        "week_id": result["week_id"], "sources": result["source_summary"], "audiences": result["audience_occurrences"],
        "events_with_drive_times": result.get("events_with_drive_times", 0),
    }))


if __name__ == "__main__":
    main()
