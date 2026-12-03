from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from sl_emails.domain.dates import iso_to_date, utc_now_iso, week_end_for
from sl_emails.domain.weekly import WeeklyDraftRecord, WeeklyEventRecord, athletics_status, default_audience_copy_overrides, default_copy_overrides, default_delivery_state
from sl_emails.ingest.athletics_ical import fetch_athletics_calendars
from sl_emails.ingest.generate_games import fetch_arts_events, is_varsity_game
from sl_emails.services.drive_time_cache import DriveTimeCache
from sl_emails.services.drive_times import fetch_drive_times, refresh_drive_time_metadata
from sl_emails.services.event_shapes import (
    SourceFetchStatus,
    WeekEventsFetchResult,
    dedupe_source_ids,
    event_id_for_source_id,
    fetch_week_events,
    poster_event_to_weekly_event_payload,
)
from sl_emails.services.weekly_store import WeeklyDraftConflict, WeeklyEmailStore, assert_week_editable


SOURCE_FEEDS = ("athletics", "arts")
# Staff own these outright; a refresh never touches them.
STAFF_FIELDS = ("status", "description", "link", "audiences", "icon")
# The feed owns these, but staff may correct them. A refresh keeps a correction, spotted by
# comparing the event with the feed values recorded in metadata.source_values at the last import.
CORRECTABLE_FIELDS = ("title", "subtitle", "category", "kind", "start_date", "end_date", "time_text", "location")
# The dashboard derives team from title and opponent from subtitle, so they travel together.
PAIRED_FIELDS = {"title": ("team",), "subtitle": ("opponent",)}
CHANGE_TYPES = ("added", "removed", "restored", "date_changed", "time_changed", "location_changed", "status_changed")


@dataclass
class WeeklyIngestResult:
    week_id: str
    action: str
    reason: str
    week: Any
    source_summary: dict[str, int]
    source_health: list[dict[str, Any]]
    changes: dict[str, Any] | None = None


class WeeklySourceFetchError(RuntimeError):
    def __init__(self, message: str, *, source_health: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.source_health = source_health


def _source_summary(events: list[Any]) -> dict[str, int]:
    athletics = sum(1 for event in events if event.source == "athletics")
    arts = sum(1 for event in events if event.source == "arts")
    return {
        "athletics_events": athletics,
        "arts_events": arts,
        "total_events": len(events),
    }


def _source_failure_message(fetch_result: WeekEventsFetchResult) -> str:
    failed = [
        f"{status.source}: {status.error or 'fetch failed'}"
        for status in fetch_result.source_statuses
        if not status.ok
    ]
    return "Unable to fetch all weekly event sources. " + "; ".join(failed)


def _coerce_fetch_result(fetch_result: Any) -> WeekEventsFetchResult:
    if isinstance(fetch_result, WeekEventsFetchResult):
        return fetch_result
    events = list(fetch_result) if isinstance(fetch_result, list) else []
    fetched_at = utc_now_iso()
    return WeekEventsFetchResult(
        events=events,
        source_statuses=[
            SourceFetchStatus(source="athletics", ok=True, event_count=sum(1 for event in events if getattr(event, "source", "") == "athletics"), error="", fetched_at=fetched_at),
            SourceFetchStatus(source="arts", ok=True, event_count=sum(1 for event in events if getattr(event, "source", "") == "arts"), error="", fetched_at=fetched_at),
        ],
    )


def _comparable(field: str, value: Any) -> str:
    text = " ".join(str(value if value is not None else "").split()).casefold()
    # "5:45PM", "5:45 PM" and "5:45 p.m." are the same time.
    return re.sub(r"[\s.]", "", text) if field == "time_text" else text


def _same(field: str, left: Any, right: Any) -> bool:
    return _comparable(field, left) == _comparable(field, right)


def _with_source_values(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize a fresh source payload the way the store will, and record the feed's values."""
    event = WeeklyEventRecord.from_dict(payload).to_dict()
    event["metadata"] = {
        **event["metadata"],
        "source_values": {field: event[field] for field in CORRECTABLE_FIELDS},
    }
    return event


def _fetch_source_events(week_id: str) -> tuple[list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]:
    start_date = iso_to_date(week_id)
    end_date = iso_to_date(week_end_for(week_id))
    fetch_result = _coerce_fetch_result(fetch_week_events(
        start_date,
        end_date,
        scrape_athletics_schedule=fetch_athletics_calendars,
        fetch_arts_events=fetch_arts_events,
        is_varsity_game=is_varsity_game,
    ))
    if not fetch_result.ok:
        raise WeeklySourceFetchError(
            _source_failure_message(fetch_result),
            source_health=fetch_result.status_dicts(),
        )

    timestamp = utc_now_iso()
    payloads = dedupe_source_ids([poster_event_to_weekly_event_payload(event, timestamp=timestamp) for event in fetch_result.events])
    return [_with_source_values(payload) for payload in payloads], _source_summary(fetch_result.events), fetch_result.status_dicts()


def _is_tracked_source_event(event: dict[str, Any]) -> bool:
    source_id = str(event.get("source_id") or "")
    return event.get("source") in SOURCE_FEEDS and bool(source_id) and event.get("id") == event_id_for_source_id(source_id)


def _is_legacy_source_event(event: dict[str, Any]) -> bool:
    # Imported before stable IDs, when id and source_id were one hash of title, time and location.
    source_id = str(event.get("source_id") or "")
    return event.get("source") in SOURCE_FEEDS and (not source_id or (":" not in source_id and event.get("id") == source_id))


def _loose_key(event: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(event.get("source") or ""),
        _comparable("title", event.get("team") or event.get("title")),
        _comparable("opponent", event.get("opponent")),
        str(event.get("start_date") or ""),
    )


def _day_label(iso_date: str) -> str:
    try:
        parsed = iso_to_date(iso_date)
    except ValueError:
        return iso_date
    return f"{parsed.strftime('%a %b')} {parsed.day}"


def _date_span_label(start_date: str, end_date: str) -> str:
    if not end_date or end_date == start_date:
        return _day_label(start_date)
    return f"{_day_label(start_date)} – {_day_label(end_date)}"


def _event_label(event: dict[str, Any]) -> str:
    title = str(event.get("title") or "Untitled event")
    subtitle = str(event.get("subtitle") or "")
    if event.get("kind") == "game" and subtitle:
        title = f"{title} {subtitle}"
    return f"{title} · {_day_label(str(event.get('start_date') or ''))}"


def _change(change_type: str, event: dict[str, Any], detail: str, **fields: Any) -> dict[str, Any]:
    return {
        "type": change_type,
        "event_id": event.get("id", ""),
        "source_id": event.get("source_id", ""),
        "source": event.get("source", ""),
        "start_date": event.get("start_date", ""),
        "label": _event_label(event),
        "detail": detail,
        **fields,
    }


def _field_change(change_type: str, event: dict[str, Any], *, before: str, after: str, kept_edit: bool, current: str) -> dict[str, Any]:
    detail = f"{before or 'blank'} → {after or 'blank'}"
    if kept_edit:
        detail += f"; kept your edit ({current})"
    return _change(change_type, event, detail, before=before, after=after, kept_edit=kept_edit)


def _merge_source_event(existing: dict[str, Any], incoming: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    existing_metadata = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else {}
    recorded = existing_metadata.get("source_values") if isinstance(existing_metadata.get("source_values"), dict) else None

    event = dict(incoming)
    event["created_at"] = existing.get("created_at") or incoming.get("created_at", "")
    for field in STAFF_FIELDS:
        event[field] = existing.get(field)

    # Without recorded feed values (drafts imported before this existed) edits can't be told apart
    # from feed values, so the feed wins.
    corrected: set[str] = set()
    for field in CORRECTABLE_FIELDS:
        if recorded is None or field not in recorded:
            continue
        if _same(field, existing.get(field), recorded[field]) or _same(field, existing.get(field), incoming.get(field)):
            continue
        event[field] = existing.get(field)
        for paired in PAIRED_FIELDS.get(field, ()):
            event[paired] = existing.get(paired, event.get(paired))
        corrected.add(field)

    def previous(field: str) -> Any:
        if recorded is not None and field in recorded:
            return recorded[field]
        return existing.get(field)

    changes: list[dict[str, Any]] = []
    if not (_same("start_date", previous("start_date"), incoming.get("start_date")) and _same("end_date", previous("end_date"), incoming.get("end_date"))):
        changes.append(
            _field_change(
                "date_changed",
                event,
                before=_date_span_label(str(previous("start_date") or ""), str(previous("end_date") or "")),
                after=_date_span_label(str(incoming.get("start_date") or ""), str(incoming.get("end_date") or "")),
                kept_edit=bool(corrected & {"start_date", "end_date"}),
                current=_date_span_label(str(event.get("start_date") or ""), str(event.get("end_date") or "")),
            )
        )
    for field, change_type in (("time_text", "time_changed"), ("location", "location_changed")):
        if not _same(field, previous(field), incoming.get(field)):
            changes.append(
                _field_change(
                    change_type,
                    event,
                    before=str(previous(field) or ""),
                    after=str(incoming.get(field) or ""),
                    kept_edit=field in corrected,
                    current=str(event.get(field) or ""),
                )
            )

    incoming_metadata = incoming.get("metadata") if isinstance(incoming.get("metadata"), dict) else {}
    old_status = str(existing_metadata.get("source_status") or "")
    new_status = str(incoming_metadata.get("source_status") or "")
    if not _same("source_status", old_status, new_status):
        detail = f"Now {new_status}" if new_status else f"Status cleared (was {old_status})"
        changes.append(_change("status_changed", event, detail, before=old_status, after=new_status))

    metadata = {**existing_metadata, **incoming_metadata}
    if not new_status:
        metadata.pop("source_status", None)
    if metadata.pop("removed_from_source", False):
        status_before_removal = metadata.pop("status_before_removal", "active")
        metadata.pop("removed_from_source_at", None)
        if event.get("status") == "hidden":
            event["status"] = status_before_removal or "active"
        changes.append(_change("restored", event, "Back on the source calendar; visibility restored"))
    event["metadata"] = metadata
    return event, changes


def _mark_removed(event: dict[str, Any], timestamp: str) -> tuple[dict[str, Any], bool]:
    metadata = dict(event.get("metadata") if isinstance(event.get("metadata"), dict) else {})
    if metadata.get("removed_from_source"):
        return event, False
    metadata.update(
        {
            "removed_from_source": True,
            "removed_from_source_at": timestamp,
            "status_before_removal": event.get("status") or "active",
        }
    )
    return {**event, "status": "hidden", "metadata": metadata}, True


def merge_source_events(
    existing_events: list[dict[str, Any]],
    incoming_events: list[dict[str, Any]],
    *,
    previously_imported: set[str],
    timestamp: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge a fresh source fetch into a draft's events by source_id.

    Feed fields update unless staff corrected them; staff fields are kept; events new to the
    feed are added unless staff deleted them earlier; events gone from the feed are hidden and
    flagged rather than deleted. Returns the merged events and a list of change records.
    """
    incoming_by_source_id: dict[str, dict[str, Any]] = {}
    for payload in incoming_events:
        incoming_by_source_id.setdefault(payload["source_id"], payload)

    merged: list[dict[str, Any]] = []
    tracked: dict[str, dict[str, Any]] = {}
    legacy: list[dict[str, Any]] = []
    for event in existing_events:
        if _is_tracked_source_event(event) and event["source_id"] not in tracked:
            tracked[event["source_id"]] = event
        elif _is_legacy_source_event(event):
            legacy.append(event)
        else:
            merged.append(event)  # custom events and staff duplicates of imported rows

    # Pair pre-stable-ID rows with the feed once, by team, opponent and date.
    unclaimed: dict[tuple[str, str, str, str], list[str]] = {}
    for source_id, payload in incoming_by_source_id.items():
        if source_id not in tracked:
            unclaimed.setdefault(_loose_key(payload), []).append(source_id)
    unmatched_legacy: list[dict[str, Any]] = []
    for event in legacy:
        candidates = unclaimed.get(_loose_key(event), [])
        if len(candidates) == 1:
            tracked[candidates.pop()] = event
        else:
            unmatched_legacy.append(event)

    changes: list[dict[str, Any]] = []
    for source_id, payload in incoming_by_source_id.items():
        existing = tracked.pop(source_id, None)
        if existing is None:
            if source_id in previously_imported:
                continue  # staff deleted this imported row; leave it deleted
            merged.append(payload)
            changes.append(_change("added", payload, f"{payload.get('time_text') or 'TBA'} · {payload.get('location') or 'TBA'}"))
            continue
        event, event_changes = _merge_source_event(existing, payload)
        merged.append(event)
        changes.extend(event_changes)

    for event in [*tracked.values(), *unmatched_legacy]:
        hidden_event, newly_removed = _mark_removed(event, timestamp)
        merged.append(hidden_event)
        if newly_removed:
            changes.append(_change("removed", hidden_event, "No longer on the source calendar for this week; hidden"))

    return merged, changes


def _change_report(changes: list[dict[str, Any]], timestamp: str) -> dict[str, Any]:
    counts = {change_type: sum(1 for change in changes if change["type"] == change_type) for change_type in CHANGE_TYPES}
    counts["kept_edits"] = sum(1 for change in changes if change.get("kept_edit"))
    return {
        "refreshed_at": timestamp,
        "total": len(changes),
        "counts": counts,
        "items": changes,
    }


def _imported_source_ids(existing: WeeklyDraftRecord | None) -> set[str]:
    source_sync = existing.metadata.get("source_sync") if existing is not None else None
    imported = source_sync.get("imported_source_ids") if isinstance(source_sync, dict) else None
    return {str(item) for item in imported} if isinstance(imported, list) else set()


def _build_source_payload(
    *,
    week_id: str,
    heading: str,
    notes: str,
    subject_overrides: dict[str, str],
    delivery: dict[str, Any],
    copy_overrides: dict[str, str],
    copy_overrides_by_audience: dict[str, dict[str, str]],
    existing: WeeklyDraftRecord | None,
    drive_time_cache: DriveTimeCache | None,
) -> tuple[dict[str, Any], dict[str, int], list[dict[str, Any]], dict[str, Any] | None]:
    source_events, source_summary, source_health = _fetch_source_events(week_id)
    previously_imported = _imported_source_ids(existing)
    source_sync: dict[str, Any] = {
        "imported_source_ids": sorted(previously_imported | {event["source_id"] for event in source_events}),
    }
    changes: dict[str, Any] | None = None
    events = source_events
    if existing is not None:
        timestamp = utc_now_iso()
        events, change_items = merge_source_events(
            [event.to_dict() for event in existing.events],
            source_events,
            previously_imported=previously_imported,
            timestamp=timestamp,
        )
        changes = _change_report(change_items, timestamp)
        source_sync["last_refresh"] = changes

    away_games = [
        event for event in events
        if event["kind"] == "game" and not event["is_home"]
        and event["status"] not in {"hidden", "inactive", "archived"}
        and not athletics_status(event["metadata"].get("source_status"))
    ]
    estimates = fetch_drive_times((event["location"] for event in away_games), cache=drive_time_cache)
    for event in away_games:
        event["metadata"] = refresh_drive_time_metadata(event["metadata"], event["location"], estimates)

    return (
        {
            "start_date": week_id,
            "end_date": week_end_for(week_id),
            "heading": heading,
            "notes": notes,
            "subject_overrides": subject_overrides,
            "delivery": delivery,
            "copy_overrides": copy_overrides,
            "copy_overrides_by_audience": copy_overrides_by_audience,
            "events": events,
            "metadata": {"source_sync": source_sync},
        },
        source_summary,
        source_health,
        changes,
    )


def scheduled_ingest_week(
    store: WeeklyEmailStore, week_id: str, *, drive_time_cache: DriveTimeCache | None = None
) -> WeeklyIngestResult:
    existing = store.get_week(week_id)
    if existing is not None:
        return WeeklyIngestResult(
            week_id=week_id,
            action="skipped",
            reason="existing_draft",
            week=existing,
            source_summary={"athletics_events": 0, "arts_events": 0, "total_events": 0},
            source_health=[],
        )

    payload, source_summary, source_health, _ = _build_source_payload(
        week_id=week_id,
        heading="This Week at Kent Denver",
        notes="",
        subject_overrides={},
        delivery=default_delivery_state(week_id),
        copy_overrides=default_copy_overrides(),
        copy_overrides_by_audience=default_audience_copy_overrides(),
        existing=None,
        drive_time_cache=drive_time_cache,
    )
    created_week = store.create_week_if_missing(week_id, payload)
    if created_week is None:
        existing = store.get_week(week_id)
        if existing is None:
            raise RuntimeError(f"Weekly draft {week_id} could not be loaded after create-if-missing")
        return WeeklyIngestResult(
            week_id=week_id,
            action="skipped",
            reason="existing_draft",
            week=existing,
            source_summary={"athletics_events": 0, "arts_events": 0, "total_events": 0},
            source_health=[],
        )

    week = created_week
    return WeeklyIngestResult(
        week_id=week_id,
        action="created",
        reason="created_from_sources",
        week=week,
        source_summary=source_summary,
        source_health=source_health,
    )


def source_refresh_week(
    store: WeeklyEmailStore, week_id: str, *, drive_time_cache: DriveTimeCache | None = None
) -> WeeklyIngestResult:
    existing = store.get_week(week_id)
    assert_week_editable(existing)
    heading = "This Week at Kent Denver"
    notes = ""
    subject_overrides: dict[str, str] = {}
    delivery = default_delivery_state(week_id)
    copy_overrides = default_copy_overrides()
    copy_overrides_by_audience = default_audience_copy_overrides()
    action = "created"
    reason = "created_from_sources"

    if existing is not None:
        heading = existing.heading
        notes = existing.notes
        subject_overrides = dict(existing.subject_overrides)
        delivery = dict(existing.delivery)
        copy_overrides = dict(existing.copy_overrides)
        copy_overrides_by_audience = {audience: dict(copy) for audience, copy in existing.copy_overrides_by_audience.items()}
        action = "refreshed"
        reason = "merged_source_events"

    payload, source_summary, source_health, changes = _build_source_payload(
        week_id=week_id,
        heading=heading,
        notes=notes,
        subject_overrides=subject_overrides,
        delivery=delivery,
        copy_overrides=copy_overrides,
        copy_overrides_by_audience=copy_overrides_by_audience,
        existing=existing,
        drive_time_cache=drive_time_cache,
    )
    if existing is None:
        week = store.create_week_if_missing(week_id, payload)
        if week is None:
            raise WeeklyDraftConflict("The draft was created during the refresh. Reload it and try again.")
    else:
        week = store.save_week(week_id, payload, expected=existing)
    return WeeklyIngestResult(
        week_id=week_id,
        action=action,
        reason=reason,
        week=week,
        source_summary=source_summary,
        source_health=source_health,
        changes=changes,
    )
