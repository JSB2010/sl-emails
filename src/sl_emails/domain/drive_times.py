"""Drive-time metadata shared by weekly email and daily signage."""

from __future__ import annotations

from typing import Any


DRIVE_TIME_ATTRIBUTION_HTML = (
    'Drive times by <a href="https://www.geoapify.com/">Geoapify</a> · '
    '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>'
)
NEARBY_VARSITY_MINUTES = 20


def venue_name(location: str) -> str:
    venue = " ".join((location or "").split())
    if venue.casefold() in {
        "", "tba", "tbd", "location tba", "location tbd", "to be announced",
        "to be determined", "on campus", "away", "various locations",
    }:
        return ""
    return venue


def saved_drive_minutes(metadata: dict[str, Any], location: str) -> int | None:
    # A staff edit to the venue invalidates the saved estimate until the next refresh.
    drive_time = metadata.get("drive_time")
    if not isinstance(drive_time, dict) or drive_time.get("venue") != venue_name(location).casefold():
        return None
    minutes = drive_time.get("minutes")
    return minutes if type(minutes) is int and minutes > 0 else None


def drive_time_text(minutes: int) -> str:
    return f"{minutes} {'minute' if minutes == 1 else 'minutes'} away"
