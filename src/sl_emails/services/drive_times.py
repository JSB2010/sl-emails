"""Look up free-flow driving times in Geoapify during a schedule refresh."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
import os
import re
from time import monotonic, sleep
from typing import Any, Iterable

from google.api_core.exceptions import GoogleAPICallError, RetryError
import requests

from ..domain.drive_times import saved_drive_minutes, venue_name
from .drive_time_cache import DriveTimeCache


LOGGER = logging.getLogger(__name__)
# Kent Denver School, 4000 East Quincy Avenue, at the campus entrance.
CAMPUS_LAT, CAMPUS_LON = 39.6337447, -104.9404787
GEOAPIFY_URL = "https://api.geoapify.com/v1"
# These published calendar labels need a verified street address or facility
# name to disambiguate the venue or find it in Geoapify.
VENUE_LOOKUPS = {
    "apex tennis/ice arena": "6430 Miller Street, Arvada, CO",
    "arvada west hs": "11595 Allendale Drive, Arvada, CO",
    "cadet ice arena-air force academy": "2169 Field House Drive, Colorado Springs, CO",
    "centennial public stadium": "4401 East Arapahoe Road, Centennial, CO",
    "cherry hills christian": "3900 Grace Boulevard, Highlands Ranch, CO",
    "cheyenne mountain": "1200 Cresta Road, Colorado Springs, CO",
    "city park": "2350 East 23rd Avenue, Denver, CO",
    "colorado academy": "3800 South Pierce Street, Lakewood, CO",
    "denver christian": "3898 South Teller Street, Lakewood, CO",
    "denver east high school": "1600 City Park Esplanade, Denver, CO",
    "denver south": "1700 East Louisiana Avenue, Denver, CO",
    "denver west h.s.": "951 Elati Street, Denver, CO",
    "faith christian academy": "4890 Carr Street, Arvada, CO",
    "hamilton gym-du": "2240 East Buchtel Boulevard, Denver, CO",
    "holly tennis center": "6651 South Krameria Way, Centennial, CO",
    "jefferson academy high school": "11251 Reed Way, Broomfield, CO",
    "legacy stadium": "Legacy Stadium, Aurora, CO",
    "mullen high school": "3601 South Lowell Boulevard, Denver, CO",
    # The district lists Delaware Drive. Geoapify indexes the stadium under North Delaware Street.
    "north stadium": "12500 North Delaware Street, Westminster, CO",
    "peak to peak": "800 Merlin Drive, Lafayette, CO",
    "regis high school": "Regis Jesuit High School",
    "the classical academy": "975 Stout Road, Colorado Springs, CO",
    "the greeley ice haus rink": "900 8th Avenue, Greeley, CO",
    "washington park": "701 South Franklin Street, Denver, CO",
}
# ISDenver has gyms on two campuses. The calendar must supply the campus or street address.
VENUES_REQUIRING_DETAILS = {"international school of denver"}
STREET_ABBREVIATIONS = {
    "n": "north", "s": "south", "e": "east", "w": "west",
    "ave": "avenue", "blvd": "boulevard", "cir": "circle", "ct": "court",
    "dr": "drive", "hwy": "highway", "ln": "lane", "pkwy": "parkway",
    "pl": "place", "rd": "road", "st": "street", "ter": "terrace",
}


class GeoapifyError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _words(value: str) -> list[str]:
    normalized = re.sub(r"\bst\.(?=\s)", "saint", value.casefold())
    normalized = re.sub(r"\bh\.?\s*s\b\.?", "high school", normalized)
    normalized = normalized.replace("’", "").replace("'", "")
    return [word for word in re.findall(r"[a-z0-9]+", normalized) if word != "the"]


def _street_words(value: str) -> list[str]:
    return [STREET_ABBREVIATIONS.get(word, word) for word in re.findall(r"[a-z0-9]+", value.casefold())]


def _venue_match_score(result: dict[str, Any], venue: str) -> int:
    *address_parts, last_part = venue.split(",")
    state = re.fullmatch(r"\s*([A-Z]{2})(?:\s+\d{5}(?:-\d{4})?)?\s*", last_part.upper())
    if result.get("state_code") != (state[1] if state else "CO"):
        return 0
    title = (address_parts or [last_part])[0]
    city = address_parts[1] if state and len(address_parts) > 1 else ""
    if city and not set(_words(city)) <= set(_words(str(result.get("city") or ""))):
        return 0
    result_type = result.get("result_type")
    if address := re.match(r"^(\d+[a-z]?)\s", title, re.IGNORECASE):
        rank = result.get("rank") or {}
        confidence = rank.get("confidence") if isinstance(rank, dict) else None
        return 3 if (
            result_type in {"amenity", "building"}
            and type(confidence) in {int, float}
            and confidence >= 0.8
            and str(result.get("housenumber") or "").casefold() == address[1].casefold()
            and _street_words(title[address.end():]) == _street_words(str(result.get("street") or ""))
        ) else 0
    label = str(result.get("name") or result.get("address_line1") or "")
    name_words = _words(label)
    query_words = _words(title)
    if not query_words or result_type not in {"amenity", "building"}:
        return 0
    if name_words == query_words:
        return 3
    if len(query_words) >= 2 and not label.casefold().endswith(("parking lot", "parking garage")):
        name_iter = iter(name_words)
        # Preserve word order and never fill gaps using city or county names.
        if all(word in name_iter for word in query_words):
            return 2
    return 0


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
                raise GeoapifyError(f"{endpoint} returned HTTP {response.status_code}", status=response.status_code)
            payload = response.json()
            if not isinstance(payload, dict):
                raise GeoapifyError(f"{endpoint} returned an unexpected response")
            return payload
        except (requests.RequestException, ValueError):
            # Requests exceptions can contain a URL with the API key.
            raise GeoapifyError(f"{endpoint} was unavailable") from None

    def resolve_venue(self, venue: str) -> dict[str, Any] | None:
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
        best_score = 0
        places = []
        for place in matches:
            if not isinstance(place, dict) or _coordinates(place) is None:
                continue
            score = _venue_match_score(place, venue)
            if score > best_score:
                best_score, places = score, [place]
            elif score == best_score and score:
                places.append(place)
        if not places:
            return None
        # Duplicate records for one facility are common. Leave the time blank
        # when otherwise matching results are in different parts of town.
        lat, lon = _coordinates(places[0])
        if any(
            abs(lat - other_lat) > 0.012 or abs(lon - other_lon) > 0.016
            for other_lat, other_lon in map(_coordinates, places[1:])
        ):
            return None
        return places[0]

    def route_minutes(self, lat: float, lon: float) -> int | None:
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

    def minutes_to(self, venue: str) -> int | None:
        if place := self.resolve_venue(venue):
            return self.route_minutes(*_coordinates(place))
        return None


def _coordinates(place: dict[str, Any]) -> tuple[float, float] | None:
    try:
        lat, lon = float(place["lat"]), float(place["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def fetch_drive_times(
    locations: Iterable[str], *, cache: DriveTimeCache | None = None
) -> dict[str, int | None]:
    """Return a time or confirmed no match per venue. Omit lookups that fail."""
    api_key = os.getenv("GEOAPIFY_API_KEY", "").strip()
    if not api_key:
        return {}
    venues = {venue.casefold(): venue for location in locations if (venue := venue_name(location))}
    unresolved = {key: None for key in venues.keys() & VENUES_REQUIRING_DETAILS}
    venues = {key: VENUE_LOOKUPS.get(key, venue) for key, venue in venues.items() if key not in unresolved}
    lookups = {lookup.casefold(): lookup for lookup in venues.values()}
    if not lookups:
        return unresolved

    cached: dict[str, int | None] = {}
    if cache is not None:
        try:
            cached = cache.load(list(lookups), datetime.now(timezone.utc))
        except (GoogleAPICallError, RetryError, RuntimeError) as error:
            LOGGER.warning("Drive-time cache read unavailable: %s", type(error).__name__)
    estimates: dict[str, int | None] = {}
    if len(cached) < len(lookups):
        with requests.Session() as session:
            geoapify = _Geoapify(session, api_key)
            consecutive_errors = 0
            for key, lookup in lookups.items():
                if key in cached:
                    continue
                try:
                    estimates[key] = geoapify.minutes_to(lookup)
                    consecutive_errors = 0
                except GeoapifyError as error:
                    LOGGER.warning("Away-game drive-time lookup unavailable: %s", error)
                    consecutive_errors += 1
                    if error.status in {401, 403, 429} or consecutive_errors >= 3:
                        break
    if cache is not None and estimates:
        try:
            cache.save(estimates, datetime.now(timezone.utc))
        except (GoogleAPICallError, RetryError, RuntimeError) as error:
            LOGGER.warning("Drive-time cache write unavailable: %s", type(error).__name__)
    resolved = {**cached, **estimates}
    return {**unresolved, **{
        key: resolved[lookup.casefold()] for key, lookup in venues.items() if lookup.casefold() in resolved
    }}


def refresh_drive_time_metadata(
    metadata: dict[str, Any], location: str, estimates: dict[str, int | None]
) -> dict[str, Any]:
    updated = dict(metadata)
    venue = venue_name(location).casefold()
    if (minutes := estimates.get(venue)) is not None:
        updated["drive_time"] = {"venue": venue, "minutes": minutes}
    elif venue in estimates or saved_drive_minutes(metadata, location) is None:
        updated.pop("drive_time", None)
    return updated
