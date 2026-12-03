"""Store venue drive times for reuse across weekly email and signage refreshes."""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
from typing import Protocol


DRIVE_TIME_CACHE_COLLECTION = "athleticsDriveTimes"
MATCH_LIFETIME = timedelta(days=30)
NO_MATCH_LIFETIME = timedelta(days=1)
# Increment when the origin, routing profile, or venue resolution rules change.
CACHE_VERSION = 1


class DriveTimeCache(Protocol):
    def load(self, venues: list[str], now: datetime) -> dict[str, int | None]: ...

    def save(self, estimates: dict[str, int | None], now: datetime) -> None: ...


class FirestoreDriveTimeCache:
    def __init__(self, get_client) -> None:
        self._get_client = get_client

    @staticmethod
    def _document_id(venue: str) -> str:
        return hashlib.sha256(f"{CACHE_VERSION}:{venue}".encode()).hexdigest()

    def load(self, venues: list[str], now: datetime) -> dict[str, int | None]:
        client = self._get_client()
        collection = client.collection(DRIVE_TIME_CACHE_COLLECTION)
        keys = {self._document_id(venue): venue for venue in venues}
        snapshots = client.get_all(
            [collection.document(key) for key in keys],
            field_paths=["minutes", "expires_at"],
            retry=None,
            timeout=5,
        )
        estimates: dict[str, int | None] = {}
        for snapshot in snapshots:
            record = snapshot.to_dict() if snapshot is not None and snapshot.exists else None
            if not record or "minutes" not in record:
                continue
            expiry = record.get("expires_at")
            minutes = record["minutes"]
            if (
                isinstance(expiry, datetime) and expiry.tzinfo is not None and expiry > now
                and (minutes is None or (type(minutes) is int and minutes > 0))
            ):
                estimates[keys[snapshot.id]] = minutes
        return estimates

    def save(self, estimates: dict[str, int | None], now: datetime) -> None:
        client = self._get_client()
        collection = client.collection(DRIVE_TIME_CACHE_COLLECTION)
        batch = client.batch()
        for venue, minutes in estimates.items():
            batch.set(collection.document(self._document_id(venue)), {
                "minutes": minutes,
                "expires_at": now + (MATCH_LIFETIME if minutes is not None else NO_MATCH_LIFETIME),
            })
        batch.commit(retry=None, timeout=5)
