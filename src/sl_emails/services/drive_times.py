"""Look up free-flow driving times in Geoapify during a schedule refresh."""

from __future__ import annotations

import logging
import math
import os
import re
from time import monotonic, sleep
from typing import Any, Iterable

import requests

from ..domain.drive_times import saved_drive_minutes, venue_name


LOGGER = logging.getLogger(__name__)
# Kent Denver School, 4000 East Quincy Avenue, at the campus entrance.
CAMPUS_LAT, CAMPUS_LON = 39.6337447, -104.9404787
GEOAPIFY_URL = "https://api.geoapify.com/v1"
# The rink is inside the Cadet Field House and isn't indexed under its feed name.
# Address: https://goairforcefalcons.com/sports/2018/6/21/icerink-rules-html
VENUE_ADDRESSES = {
    "cadet ice arena-air force academy": "2169 Field House Drive, Colorado Springs, CO",
}


class GeoapifyError(RuntimeError):
    pass


def _words(value: str) -> set[str]:
    normalized = re.sub(r"\bst\.(?=\s)", "saint", value.casefold())
    normalized = normalized.replace("’", "").replace("'", "")
    return set(re.findall(r"[a-z0-9]+", normalized)) - {"the"}


def _matches_venue(result: dict[str, Any], venue: str) -> bool:
    if result.get("result_type") not in {"amenity", "building"}:
        return False
    if address := re.match(r"^(\d+[a-z]?)\s", venue, re.IGNORECASE):
        rank = result.get("rank") or {}
        confidence = rank.get("confidence") if isinstance(rank, dict) else None
        return (
            type(confidence) in {int, float}
            and confidence >= 0.8
            and rank.get("match_type") in {"full_match", "inner_part", "match_by_building"}
            and str(result.get("housenumber") or "").casefold() == address[1].casefold()
        )
    label = str(result.get("name") or result.get("address_line1") or "")
    name_words = _words(label)
    query_words = _words(venue)
    location_words = _words(" ".join(str(result.get(key) or "") for key in ("city", "state", "state_code")))
    return bool(name_words & query_words) and query_words <= (name_words | location_words)


class _Geoapify:
    def __init__(self, session: requests.Session, api_key: str) -> None:
        self.session = session
        self.api_key = api_key
        self.next_request = 0.0

    def _get(self, endpoint: str, **parameters: Any) -> dict[str, Any]:
        # The Free plan allows five requests per second. Space each refresh's
        # requests out so a week with many venues doesn't send them in a burst.
        sleep(max(0, self.next_request - monotonic()))
        self.next_request = monotonic() + 0.25
        try:
            response = self.session.get(
                f"{GEOAPIFY_URL}/{endpoint}",
                params={**parameters, "apiKey": self.api_key},
                timeout=(3, 5),
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise GeoapifyError(f"{endpoint} returned HTTP {response.status_code}")
            payload = response.json()
            if not isinstance(payload, dict):
                raise GeoapifyError(f"{endpoint} returned an unexpected response")
            return payload
        except (requests.RequestException, ValueError):
            # Requests exceptions can contain a URL with the API key.
            raise GeoapifyError(f"{endpoint} was unavailable") from None

    def minutes_to(self, venue: str) -> int | None:
        matches = self._get(
            "geocode/autocomplete",
            text=venue,
            lang="en",
            limit=5,
            filter="countrycode:us",
            bias=f"proximity:{CAMPUS_LON},{CAMPUS_LAT}",
            format="json",
        ).get("results") or []
        if not isinstance(matches, list):
            raise GeoapifyError("geocode/autocomplete returned an unexpected result list")
        places = [place for place in matches if isinstance(place, dict) and _matches_venue(place, venue)]
        local_places = [place for place in places if place.get("state_code") == "CO"]
        places = local_places or places
        if not places:
            return None
        destination = places[0]
        try:
            lat, lon = float(destination["lat"]), float(destination["lon"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        # Duplicate records for one facility are common. Leave the time blank
        # when otherwise matching results are in different parts of town.
        if any(
            abs(lat - other["lat"]) > 0.025 or abs(lon - other["lon"]) > 0.035
            for other in places[1:]
            if isinstance(other.get("lat"), (int, float)) and isinstance(other.get("lon"), (int, float))
        ):
            return None

        features = self._get(
            "routing",
            waypoints=f"{CAMPUS_LAT},{CAMPUS_LON}|{lat},{lon}",
            mode="drive",
            traffic="free_flow",
        ).get("features") or []
        if not features:
            return None
        if not isinstance(features, list) or not isinstance(features[0], dict):
            raise GeoapifyError("routing returned an unexpected feature list")
        properties = features[0].get("properties")
        seconds = properties.get("time") if isinstance(properties, dict) else None
        if type(seconds) not in {int, float} or not math.isfinite(seconds) or seconds <= 0:
            return None
        return max(1, math.floor(seconds / 60 + 0.5))


def fetch_drive_times(locations: Iterable[str]) -> dict[str, int]:
    """Return one estimate per distinct venue, with partial results if Geoapify fails."""
    api_key = os.getenv("GEOAPIFY_API_KEY", "").strip()
    venues = {venue.casefold(): venue for location in locations if (venue := venue_name(location))}
    if not api_key or not venues:
        return {}

    estimates: dict[str, int] = {}
    with requests.Session() as session:
        geoapify = _Geoapify(session, api_key)
        try:
            for key, venue in venues.items():
                if (minutes := geoapify.minutes_to(VENUE_ADDRESSES.get(key, venue))) is not None:
                    estimates[key] = minutes
        except GeoapifyError as error:
            LOGGER.warning("Away-game drive-time refresh incomplete: %s", error)
    return estimates


def refresh_drive_time_metadata(
    metadata: dict[str, Any], location: str, estimates: dict[str, int]
) -> dict[str, Any]:
    updated = dict(metadata)
    venue = venue_name(location).casefold()
    if venue in estimates:
        updated["drive_time"] = {"venue": venue, "minutes": estimates[venue]}
    elif saved_drive_minutes(metadata, location) is None:
        updated.pop("drive_time", None)
    return updated
