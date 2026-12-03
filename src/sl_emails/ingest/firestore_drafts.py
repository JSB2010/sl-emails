#!/usr/bin/env python3
"""Legacy helpers for publishing weekly email draft data to Firestore via REST.

The production sports scheduler now uses the deployed app plus Apps Script instead
of this direct REST publish path. Keep this module only for manual tooling and
migration compatibility.
"""

from __future__ import annotations

from typing import Any

import requests

from sl_emails.contracts.firestore_week_shape import (
    EMAIL_WEEKS_COLLECTION,
    EVENTS_SUBCOLLECTION,
    build_week_draft_document,
)
from sl_emails.domain.weekly import DEFAULT_HEADING


def _to_firestore_value(value: Any) -> dict[str, Any]:
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int) and not isinstance(value, bool):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, dict):
        return {"mapValue": {"fields": {key: _to_firestore_value(nested) for key, nested in value.items()}}}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_to_firestore_value(item) for item in value]}}
    raise TypeError(f"Unsupported Firestore value type: {type(value)!r}")


def _headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }


def _create_document_write(name: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "update": {"name": name, "fields": {key: _to_firestore_value(value) for key, value in payload.items()}},
        "currentDocument": {"exists": False},
    }


def create_week_draft(
    *,
    document: dict[str, Any],
    access_token: str,
    project_id: str,
    database_id: str = "(default)",
    collection: str = EMAIL_WEEKS_COLLECTION,
) -> str:
    if not access_token.strip():
        raise ValueError("FIRESTORE_ACCESS_TOKEN is required for Firestore draft publishing")
    if not project_id.strip():
        raise ValueError("FIRESTORE_PROJECT_ID is required for Firestore draft publishing")

    document_name = f"projects/{project_id}/databases/{database_id}/documents/{collection}/{document['weekKey']}"
    week_payload = document.get("week") if isinstance(document.get("week"), dict) else {}
    events_payload = document.get("events") if isinstance(document.get("events"), list) else []

    writes = [_create_document_write(document_name, week_payload)]
    for event in events_payload:
        event_id = str(event.get("id", "")).strip()
        if not event_id:
            raise ValueError("Imported event is missing its ID")
        writes.append(_create_document_write(f"{document_name}/{EVENTS_SUBCOLLECTION}/{event_id}", event))

    response = requests.post(
        f"https://firestore.googleapis.com/v1/projects/{project_id}/databases/{database_id}/documents:commit",
        headers=_headers(access_token),
        json={"writes": writes},
        timeout=30,
    )
    if response.status_code in {409, 412}:
        raise RuntimeError("A draft or event already exists. Use the dashboard to refresh the draft.")
    response.raise_for_status()
    return document_name


__all__ = ["DEFAULT_HEADING", "build_week_draft_document", "create_week_draft"]
