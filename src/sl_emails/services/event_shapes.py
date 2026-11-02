from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
import hashlib
import re
from typing import Any, Callable, Iterable

from ..domain.dates import event_date_for_sort, iso_to_date, normalize_to_iso_date, time_for_sort, utc_now_iso
from ..domain.styling import SOURCE_ACCENTS, accent_from_sport, source_order
from ..domain.weekly import infer_audiences


@dataclass
class PosterEvent:
    title: str
    date: str
    time: str
    location: str
    category: str
    source: str
    subtitle: str = ""
    badge: str = ""
    priority: int = 2
    accent: str = SOURCE_ACCENTS["athletics"]
    audiences: list[str] = field(default_factory=list)
    team: str = ""
    opponent: str = ""
    is_home: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)
    source_id: str = ""
    end_date: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourceFetchStatus:
    source: str
    ok: bool
    event_count: int
    error: str
    fetched_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WeekEventsFetchResult:
    events: list[PosterEvent]
    source_statuses: list[SourceFetchStatus]

    @property
    def ok(self) -> bool:
        return all(status.ok for status in self.source_statuses)

    def status_dicts(self) -> list[dict[str, Any]]:
        return [status.to_dict() for status in self.source_statuses]


def poster_event_from_dict(payload: dict[str, Any]) -> PosterEvent:
    return PosterEvent(
        title=str(payload.get("title", "")).strip() or "Untitled Event",
        subtitle=str(payload.get("subtitle", "")).strip(),
        date=str(payload.get("date", "")).strip(),
        time=str(payload.get("time", "TBA")).strip() or "TBA",
        location=str(payload.get("location", "On Campus")).strip() or "On Campus",
        category=str(payload.get("category", "School Event")).strip() or "School Event",
        source=str(payload.get("source", "custom")).strip() or "custom",
        badge=str(payload.get("badge", "EVENT")).strip().upper() or "EVENT",
        priority=max(1, min(int(payload.get("priority", 2)), 5)),
        accent=str(payload.get("accent", SOURCE_ACCENTS["athletics"])).strip() or SOURCE_ACCENTS["athletics"],
        audiences=payload.get("audiences") if isinstance(payload.get("audiences"), list) else [],
        team=str(payload.get("team", "")).strip(),
        opponent=str(payload.get("opponent", "")).strip(),
        is_home=bool(payload.get("is_home", True)),
        metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
        source_id=str(payload.get("source_id", "")).strip(),
        end_date=str(payload.get("end_date", "")).strip(),
    )


def _short_hash(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def stable_source_id(source: str, explicit: str = "", *, title: str, opponent: str = "", start_date: str) -> str:
    """Identity of an imported event that survives time and location changes.

    Scrapers supply the feed's own ID ("athletics:<occurid>", "arts:<uid>"). When a row has
    none, fall back to a key that leaves out time and location so a reschedule within the
    same day is still the same event.
    """
    explicit = str(explicit or "").strip()
    if explicit:
        return explicit
    return f"{source}:key:{_short_hash(source, title.strip().casefold(), opponent.strip().casefold(), start_date)}"


def event_id_for_source_id(source_id: str) -> str:
    return _short_hash(source_id)


def dedupe_source_ids(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Suffix repeated source IDs (#2, #3) so fallback keys for doubleheaders stay distinct."""
    seen: dict[str, int] = {}
    for payload in payloads:
        source_id = payload["source_id"]
        seen[source_id] = seen.get(source_id, 0) + 1
        if seen[source_id] > 1:
            payload["source_id"] = f"{source_id}#{seen[source_id]}"
            payload["id"] = event_id_for_source_id(payload["source_id"])
    return payloads


def _source_end_date(event: Any, start_date: str) -> str:
    end_date = event_date_for_sort(str(getattr(event, "end_date", "") or ""))
    if end_date == date.max or end_date.isoformat() < start_date:
        return start_date
    return end_date.isoformat()


def athletics_source_metadata(event: Any) -> dict[str, Any]:
    """Scraper extras (occurrence IDs, the status cell) worth keeping on the weekly event."""
    extras = getattr(event, "source_metadata", None)
    metadata = {key: value for key, value in (extras if isinstance(extras, dict) else {}).items() if value}
    source_status = str(getattr(event, "source_status", "") or "").strip()
    if source_status:
        metadata["source_status"] = source_status
    return metadata


def priority_from_source_event(event: Any, is_varsity_game: Callable[[str], bool]) -> int:
    if getattr(event, "event_type", "game") == "arts":
        return 4
    team = getattr(event, "team", "")
    is_home = bool(getattr(event, "is_home", False))
    is_varsity = is_varsity_game(team)
    if is_home and is_varsity:
        return 4
    if is_home or is_varsity:
        return 3
    return 2


def audiences_for_bucket(school_bucket: str) -> list[str]:
    return ["middle-school"] if school_bucket == "middle_school" else ["upper-school"]


def source_event_to_weekly_event_payload(
    event: Any,
    *,
    school_bucket: str,
    is_varsity_game: Callable[[str], bool],
    timestamp: str,
) -> dict[str, Any]:
    event_type = getattr(event, "event_type", "game")
    config = event.get_sport_config() if hasattr(event, "get_sport_config") else {}
    accent = config.get("accent_color") or config.get("border_color") or SOURCE_ACCENTS["athletics"]

    start_date = normalize_to_iso_date(getattr(event, "date", ""))
    end_date = _source_end_date(event, start_date)

    if event_type == "arts":
        title = getattr(event, "title", "Untitled Event")
        category = getattr(event, "category", "arts")
        source_id = stable_source_id("arts", getattr(event, "source_id", ""), title=title, start_date=start_date)
        return {
            "id": event_id_for_source_id(source_id),
            "title": title,
            "start_date": start_date,
            "end_date": end_date,
            "time_text": getattr(event, "time", "TBA"),
            "location": getattr(event, "location", "On Campus"),
            "category": category.title(),
            "source": "arts",
            "audiences": audiences_for_bucket(school_bucket),
            "kind": "event",
            "subtitle": category.title(),
            "description": "",
            "link": "",
            "icon": "",
            "badge": "EVENT",
            "priority": 4,
            "accent": accent,
            "source_id": source_id,
            "status": "active",
            "team": getattr(event, "team", title),
            "opponent": "",
            "is_home": True,
            "metadata": {
                "school_bucket": school_bucket,
                "source_type": "arts",
                "raw_category": category,
            },
            "created_at": timestamp,
            "updated_at": timestamp,
        }

    team = getattr(event, "team", "Team Event")
    opponent = getattr(event, "opponent", "TBA")
    is_home = bool(getattr(event, "is_home", False))
    sport = getattr(event, "sport", "Athletics")
    source_id = stable_source_id("athletics", getattr(event, "source_id", ""), title=team, opponent=opponent, start_date=start_date)
    return {
        "id": event_id_for_source_id(source_id),
        "title": team,
        "start_date": start_date,
        "end_date": end_date,
        "time_text": getattr(event, "time", "TBA"),
        "location": getattr(event, "location", "Location TBA"),
        "category": (sport or "Athletics").title(),
        "source": "athletics",
        "audiences": audiences_for_bucket(school_bucket),
        "kind": "game",
        "subtitle": f"vs. {opponent}" if opponent else "Opponent TBA",
        "description": "",
        "link": "",
        "icon": "",
        "badge": "HOME" if is_home else "AWAY",
        "priority": priority_from_source_event(event, is_varsity_game),
        "accent": accent,
        "source_id": source_id,
        "status": "active",
        "team": team,
        "opponent": opponent,
        "is_home": is_home,
        "metadata": {
            "school_bucket": school_bucket,
            "source_type": "game",
            "sport": sport,
            **athletics_source_metadata(event),
        },
        "created_at": timestamp,
        "updated_at": timestamp,
    }


def source_event_to_poster_event(source_event: Any, is_varsity_game: Callable[[str], bool]) -> PosterEvent:
    event_type = getattr(source_event, "event_type", "game")
    start_date = normalize_to_iso_date(getattr(source_event, "date", ""))
    end_date = _source_end_date(source_event, start_date)
    if event_type == "arts":
        title = getattr(source_event, "title", "Untitled Event")
        category = getattr(source_event, "category", "arts")
        team = getattr(source_event, "team", title)
        return PosterEvent(
            title=title,
            subtitle=category.title(),
            date=start_date,
            end_date=end_date,
            source_id=stable_source_id("arts", getattr(source_event, "source_id", ""), title=title, start_date=start_date),
            time=getattr(source_event, "time", "TBA"),
            location=getattr(source_event, "location", "On Campus"),
            category=category.title(),
            source="arts",
            badge="EVENT",
            priority=4,
            accent=SOURCE_ACCENTS["arts"],
            audiences=infer_audiences(
                {
                    "title": title,
                    "team": team,
                    "date": normalize_to_iso_date(getattr(source_event, "date", "")),
                    "time": getattr(source_event, "time", ""),
                    "audiences": getattr(source_event, "audiences", None),
                },
                source="arts",
            ),
            team=team,
            metadata={"source_type": "arts", "raw_category": category},
        )

    team = getattr(source_event, "team", "Team Event")
    opponent = getattr(source_event, "opponent", "TBA")
    is_home = bool(getattr(source_event, "is_home", False))
    sport = getattr(source_event, "sport", "Athletics")
    return PosterEvent(
        title=team,
        subtitle=f"vs. {opponent}" if opponent else "Opponent TBA",
        date=start_date,
        end_date=end_date,
        source_id=stable_source_id("athletics", getattr(source_event, "source_id", ""), title=team, opponent=opponent, start_date=start_date),
        time=getattr(source_event, "time", "TBA"),
        location=getattr(source_event, "location", "Location TBA"),
        category=(sport or "Athletics").title(),
        source="athletics",
        badge="HOME" if is_home else "AWAY",
        priority=priority_from_source_event(source_event, is_varsity_game),
        accent=accent_from_sport(sport, "athletics"),
        audiences=infer_audiences({"title": team, "team": team, "audiences": getattr(source_event, "audiences", None)}, source="athletics"),
        team=team,
        opponent=opponent,
        is_home=is_home,
        metadata={"source_type": "game", "sport": sport, **athletics_source_metadata(source_event)},
    )


def normalize_custom_event(payload: dict[str, Any]) -> PosterEvent:
    title = str(payload.get("title", "")).strip()
    if not title:
        raise ValueError("Custom event title is required")
    date_value = str(payload.get("date", "")).strip()
    if not date_value:
        raise ValueError("Custom event date is required")
    iso_to_date(date_value)

    category = str(payload.get("category", "School Event")).strip() or "School Event"
    priority = max(1, min(int(payload.get("priority", 3)), 5))
    accent_raw = str(payload.get("accent", "")).strip()
    accent = accent_raw if re.fullmatch(r"#[0-9A-Fa-f]{6}", accent_raw) else SOURCE_ACCENTS["custom"]
    return PosterEvent(
        title=title,
        subtitle=str(payload.get("subtitle", category)).strip(),
        date=date_value,
        time=str(payload.get("time", "TBA")).strip() or "TBA",
        location=str(payload.get("location", "On Campus")).strip() or "On Campus",
        category=category,
        source="custom",
        badge=str(payload.get("badge", "SPECIAL")).strip().upper() or "SPECIAL",
        priority=priority,
        accent=accent,
        audiences=["middle-school", "upper-school"],
        team=title,
        metadata={"source_type": "custom"},
    )


def sort_poster_events(events: Iterable[PosterEvent]) -> list[PosterEvent]:
    return sorted(
        events,
        key=lambda event: (
            event_date_for_sort(event.date),
            time_for_sort(event.time),
            -event.priority,
            source_order(event.source),
            event.title.lower(),
        ),
    )


def merge_poster_events(base_events: Iterable[PosterEvent], custom_events: Iterable[dict[str, Any]]) -> list[PosterEvent]:
    merged = list(base_events)
    for event_payload in custom_events:
        merged.append(normalize_custom_event(event_payload))
    return sort_poster_events(merged)


def fetch_week_events(
    start: date,
    end: date,
    *,
    scrape_athletics_schedule: Callable[[str, str], list[Any]],
    fetch_arts_events: Callable[[str, str], list[Any]],
    is_varsity_game: Callable[[str], bool],
) -> WeekEventsFetchResult:
    start_str = start.strftime("%Y-%m-%d")
    end_str = end.strftime("%Y-%m-%d")
    fetched_at = utc_now_iso()
    source_events: list[Any] = []
    source_statuses: list[SourceFetchStatus] = []

    for source_name, fetcher in (
        ("athletics", scrape_athletics_schedule),
        ("arts", fetch_arts_events),
    ):
        try:
            events = list(fetcher(start_str, end_str))
        except Exception as exc:
            source_statuses.append(
                SourceFetchStatus(
                    source=source_name,
                    ok=False,
                    event_count=0,
                    error=str(exc).strip() or f"{source_name} fetch failed",
                    fetched_at=fetched_at,
                )
            )
            continue

        source_events.extend(events)
        source_statuses.append(
            SourceFetchStatus(
                source=source_name,
                ok=True,
                event_count=len(events),
                error="",
                fetched_at=fetched_at,
            )
        )

    return WeekEventsFetchResult(
        events=sort_poster_events(source_event_to_poster_event(event, is_varsity_game) for event in source_events),
        source_statuses=source_statuses,
    )


def poster_event_to_weekly_event_payload(event: PosterEvent, *, timestamp: str | None = None) -> dict[str, Any]:
    resolved_timestamp = timestamp or utc_now_iso()
    audiences = list(event.audiences) or infer_audiences({"title": event.title, "team": event.team}, source=event.source)
    kind = "game" if event.source == "athletics" else "event"
    opponent = event.opponent or (
        event.subtitle.removeprefix("vs. ").strip() if kind == "game" and event.subtitle.startswith("vs. ") else ""
    )
    source_id = stable_source_id(
        event.source,
        event.source_id,
        title=event.team or event.title,
        opponent=opponent,
        start_date=event.date,
    )
    metadata = dict(event.metadata)
    metadata.setdefault("source_type", "game" if kind == "game" else event.source)

    return {
        "id": event_id_for_source_id(source_id),
        "title": event.title,
        "start_date": event.date,
        "end_date": event.end_date if event.end_date and event.end_date >= event.date else event.date,
        "time_text": event.time,
        "location": event.location,
        "category": event.category,
        "source": event.source,
        "audiences": audiences,
        "kind": kind,
        "subtitle": event.subtitle,
        "description": "",
        "link": "",
        "badge": event.badge,
        "priority": event.priority,
        "accent": event.accent,
        "source_id": source_id,
        "status": "active",
        "team": event.team or event.title,
        "opponent": opponent,
        "is_home": event.is_home,
        "metadata": metadata,
        "created_at": resolved_timestamp,
        "updated_at": resolved_timestamp,
    }
