from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

from sl_emails.ingest.generate_games import Game, pick_email_highlights
from sl_emails.services import drive_times, signage_ingest, weekly_ingest
from sl_emails.services.activity_log import MemoryActivityLogStore
from sl_emails.services.admin_settings import MemoryAdminSettingsStore
from sl_emails.services.drive_time_cache import FirestoreDriveTimeCache
from sl_emails.services.event_shapes import PosterEvent
from sl_emails.services.signage_store import MemorySignageStore
from sl_emails.services.weekly_store import MemoryWeeklyEmailStore
from sl_emails.web import create_app


WEEK = "2026-12-07"
DAY = "2026-12-09"
AUTH = {"X-Automation-Key": "test-automation", "X-Email-Actor": "google-apps-script"}
NAME = "Graland Country Day"
ADDRESS = "3600 South Yosemite Street, Denver, CO"


def place(**fields):
    return {
        "result_type": "amenity", "name": "Graland Country Day School",
        "city": "Denver", "state_code": "CO", "lat": 39.717016, "lon": -104.9362321,
        **fields,
    }


class MockGeoapify:
    def __init__(self):
        self.calls = []
        self.geocodes = {
            NAME: [place()],
            ADDRESS: [place(
                result_type="building", housenumber="3600", street="South Yosemite Street", lat=39.65, lon=-104.87,
                rank={"match_type": "full_match", "confidence": 1.0},
            )],
        }
        self.error_status = None

    def get(self, url, *, params, timeout, allow_redirects):
        assert params["apiKey"] == "test-geoapify"
        assert not allow_redirects
        self.calls.append((url, params))
        response = requests.Response()
        response.status_code = self.error_status or 200
        if url.endswith("/geocode/autocomplete"):
            response.json = lambda: {"results": self.geocodes.get(params["text"], [])}
        else:
            assert url.endswith("/routing") and params["mode"] == "drive"
            assert params["traffic"] == "free_flow"
            assert params["waypoints"].startswith("39.6337447,-104.9404787|")
            seconds = 894 if params["waypoints"].endswith("39.717016,-104.9362321") else 1200
            response.json = lambda: {"features": [{"properties": {"time": seconds}}]}
        return response


@pytest.fixture
def geoapify(monkeypatch):
    mock = MockGeoapify()
    monkeypatch.setenv("GEOAPIFY_API_KEY", "test-geoapify")
    monkeypatch.setattr(drive_times, "sleep", lambda _: None)
    monkeypatch.setattr(drive_times.requests.Session, "get", lambda self, *a, **kw: mock.get(*a, **kw))
    return mock


def game(venue, *, title="Boys' Basketball - Varsity", home=False, source_id="athletics:1"):
    return PosterEvent(
        title=title, team=title, opponent="Graland Country Day", date=DAY, time="4 PM",
        location=venue, category="Basketball", source="athletics", is_home=home,
        badge="HOME" if home else "AWAY", source_id=source_id, audiences=["upper-school"],
        metadata={"occurrence_id": source_id},
    )


@pytest.fixture
def client():
    app = create_app({
        "TESTING": True, "SESSION_COOKIE_SECURE": False,
        "EMAILS_AUTOMATION_KEY": "test-automation",
        "EMAILS_ACTIVITY_STORE": MemoryActivityLogStore(),
        "EMAILS_SETTINGS_STORE": MemoryAdminSettingsStore(),
        "EMAILS_STORE": MemoryWeeklyEmailStore(), "SIGNAGE_STORE": MemorySignageStore(),
    })
    client = app.test_client()
    with client.session_transaction() as session:
        session["auth_user"] = {"email": "appdev@kentdenver.org", "name": "App Dev"}
    return client


def test_sunday_ingest_renders_and_saves_drive_times(client, geoapify, monkeypatch):
    canceled_game = replace(game("Canceled Venue", source_id="athletics:5"), metadata={"source_status": "Canceled"})
    events = [
        game(NAME),
        game(NAME, title="Girls' Basketball - Junior Varsity", source_id="athletics:2"),
        game(ADDRESS, title="Boys' Hockey - Varsity", source_id="athletics:3"),
        game("Home Gym", home=True, source_id="athletics:4"),
        canceled_game,
    ]
    monkeypatch.setattr(weekly_ingest, "fetch_week_events", lambda *_, **__: events)
    assert client.post(f"/api/emails/automation/weeks/{WEEK}/scheduled-ingest", headers=AUTH).status_code == 200
    assert [params["text"] for _, params in geoapify.calls if "text" in params] == [NAME, ADDRESS]
    assert len(geoapify.calls) == 4

    preview = client.post(f"/api/emails/weeks/{WEEK}/preview").get_json()["outputs"]
    upper = preview["upper-school"]["html"]
    highlights, schedule = upper.split("Full schedule", 1)
    assert "Worth the trip" in highlights
    assert "15 minutes away" in highlights
    assert "Junior" not in highlights
    assert "Hockey" not in highlights
    assert schedule.count("15 minutes away") == 2
    assert "20 minutes away" in schedule
    assert 'class="drive-time"' in schedule
    assert schedule.count('>OpenStreetMap</a>') == 1
    assert "Geoapify" not in preview["middle-school"]["html"]
    assert not client.get(f"/api/emails/weeks/{WEEK}/sender-output").get_json()["approved"]

    assert client.post(f"/api/emails/weeks/{WEEK}/approve").status_code == 200
    sender = client.get(f"/api/emails/weeks/{WEEK}/sender-output?audience=upper-school").get_json()
    assert "15 minutes away" in sender["output"]["html"]
    assert not sender["sent"]["sent"]
    assert len(geoapify.calls) == 4


def test_refresh_and_public_signage_keep_a_valid_time_during_outage(client, geoapify, monkeypatch):
    events = [game(NAME), game("Home Gym", home=True, source_id="athletics:2")]
    monkeypatch.setattr(signage_ingest, "fetch_signage_events", lambda _: [replace(event) for event in events])
    path = f"/api/signage/automation/days/{DAY}/refresh"
    assert client.post(path, headers=AUTH).status_code == 200
    geoapify.error_status = 429
    assert client.post(path, headers=AUTH).status_code == 200
    html = client.get(f"/signage?date={DAY}").get_data(as_text=True)
    assert html.count("15 minutes away") == 1
    assert 'class="event-row__drive-time">15 minutes away' in html
    assert html.count('>OpenStreetMap</a>') == 1
    assert "<footer" not in html

    events[0] = replace(events[0], location="Different Gym")
    assert client.post(path, headers=AUTH).status_code == 200
    html = client.get(f"/signage?date={DAY}").get_data(as_text=True)
    assert "Different Gym" in html
    assert "minutes away" not in html
    assert "Geoapify" not in html


def test_signage_refresh_clears_a_time_when_an_unchanged_venue_becomes_ambiguous(client, geoapify, monkeypatch):
    monkeypatch.setattr(signage_ingest, "fetch_signage_events", lambda _: [game(NAME)])
    path = f"/api/signage/automation/days/{DAY}/refresh"
    assert client.post(path, headers=AUTH).status_code == 200
    assert "15 minutes away" in client.get(f"/signage?date={DAY}").get_data(as_text=True)

    geoapify.geocodes[NAME].append(place(lat=40.2))
    assert client.post(path, headers=AUTH).status_code == 200
    assert "minutes away" not in client.get(f"/signage?date={DAY}").get_data(as_text=True)


def test_weekly_refresh_recalculates_for_a_staff_venue_correction(client, geoapify, monkeypatch):
    monkeypatch.setattr(weekly_ingest, "fetch_week_events", lambda *_, **__: [game(NAME)])
    assert client.post(f"/api/emails/automation/weeks/{WEEK}/scheduled-ingest", headers=AUTH).status_code == 200
    week = client.get(f"/api/emails/weeks/{WEEK}").get_json()["week"]
    week["events"][0]["location"] = ADDRESS
    assert client.put(f"/api/emails/weeks/{WEEK}", json=week).status_code == 200

    def upper_preview():
        return client.post(f"/api/emails/weeks/{WEEK}/preview").get_json()["outputs"]["upper-school"]["html"]

    assert "15 minutes away" not in upper_preview()
    assert client.post(f"/api/emails/weeks/{WEEK}/source-refresh").status_code == 200
    assert "20 minutes away" in upper_preview()
    assert [params["text"] for _, params in geoapify.calls if "text" in params] == [NAME, ADDRESS]


def test_venue_lookup_skips_uncertain_and_ambiguous_matches(geoapify):
    geoapify.geocodes[NAME].append(place(lat=40.2))
    geoapify.geocodes["Unknown Field"] = [place(result_type="city", name="Unknown Field")]
    assert drive_times.fetch_drive_times([NAME, "Unknown Field", "TBA"]) == {
        NAME.casefold(): None, "unknown field": None,
    }
    assert len(geoapify.calls) == 2
    assert all(url.endswith("/geocode/autocomplete") for url, _ in geoapify.calls)


def test_venue_lookup_handles_school_name_variants_and_unindexed_rink(geoapify):
    academy = "St. Mary’s Academy"
    arena = "Cadet Ice Arena-Air Force Academy"
    arena_address = "2169 Field House Drive, Colorado Springs, CO"
    geoapify.geocodes[academy] = [
        place(name="Saint Mary's Academy"),
        place(name="St. Mary's Academy", state_code="TX", lat=35.2, lon=-101.8),
    ]
    geoapify.geocodes[arena_address] = [place(
        result_type="building", housenumber="2169", street="Field House Drive",
        city="Colorado Springs", lat=39.013738, lon=-104.883725,
        rank={"match_type": "full_match", "confidence": 1.0},
    )]
    assert drive_times.fetch_drive_times([academy, arena]) == {academy.casefold(): 15, arena.casefold(): 20}


def test_venue_lookup_rejects_wrong_state_and_reordered_facility_names(geoapify):
    geoapify.geocodes["Example High School"] = [
        place(name="Example High School", state_code="IL"),
        place(name="Taft High School", city="Example"),
    ]
    geoapify.geocodes["South Stadium"] = [place(name="Stadium South Parking Lot")]
    geoapify.geocodes["Cherry Creek H.S."] = [
        place(name="Cherry Creek High School Parking Lot", lat=40.1),
        place(name="Cherry Creek High School"),
    ]
    assert drive_times.fetch_drive_times(
        ["Example High School", "South Stadium", "Cherry Creek H.S.", "California Trip",
         "International School of Denver"]
    ) == {
        "example high school": None, "south stadium": None, "cherry creek h.s.": 15,
        "international school of denver": None,
    }
    assert len(geoapify.calls) == 4


def test_address_lookup_requires_the_requested_street_and_state(geoapify):
    address = "12500 N. Delaware St., Westminster, CO"
    geoapify.geocodes[address] = [
        place(result_type="building", housenumber="12500", street=street, city="Westminster",
              state_code=state, lat=lat, rank={"confidence": 0.9})
        for street, state, lat in [
            ("Delaware Drive", "CO", 39.6),
            ("North Delaware Street", "CA", 32.5),
            ("North Delaware Street", "CO", 39.923857),
        ]
    ]
    assert drive_times.fetch_drive_times([address]) == {address.casefold(): 20}
    assert geoapify.calls[1][1]["waypoints"].endswith("|39.923857,-104.9362321")


def test_weekly_email_and_signage_reuse_the_same_venue_cache(client, geoapify, monkeypatch):
    records = {}
    cache = SimpleNamespace(
        load=lambda keys, _: {key: records[key] for key in keys if key in records},
        save=lambda values, _: records.update(values),
    )
    client.application.config["DRIVE_TIME_CACHE"] = cache
    monkeypatch.setitem(drive_times.VENUE_LOOKUPS, NAME.casefold(), ADDRESS)
    monkeypatch.setattr(weekly_ingest, "fetch_week_events", lambda *_, **__: [game(NAME)])
    monkeypatch.setattr(signage_ingest, "fetch_signage_events", lambda _: [game(ADDRESS)])
    assert client.post(f"/api/emails/automation/weeks/{WEEK}/scheduled-ingest", headers=AUTH).status_code == 200
    assert len(geoapify.calls) == 2
    assert client.post(f"/api/signage/automation/days/{DAY}/refresh", headers=AUTH).status_code == 200
    upper = client.post(f"/api/emails/weeks/{WEEK}/preview").get_json()["outputs"]["upper-school"]["html"]
    board = client.get(f"/signage?date={DAY}").get_data(as_text=True)
    assert 'class="drive-time"' in upper and "20 minutes away" in upper
    assert 'class="event-row__drive-time">20 minutes away' in board
    assert len(geoapify.calls) == 2


def test_firestore_cache_expires_routes_and_unresolved_venues_separately():
    records = {}
    client = SimpleNamespace(
        collection=lambda _: SimpleNamespace(document=lambda key: key),
        batch=lambda: SimpleNamespace(set=records.__setitem__, commit=lambda **_: None),
        get_all=lambda keys, **_: [
            SimpleNamespace(id=key, exists=True, to_dict=lambda key=key: records[key])
            for key in keys if key in records
        ],
    )
    cache = FirestoreDriveTimeCache(lambda: client)
    start = datetime(2026, 12, 3, tzinfo=timezone.utc)
    cache.save({"school": 15, "unresolved": None}, start)
    assert cache.load(["school", "unresolved"], start) == {"school": 15, "unresolved": None}
    assert cache.load(["school", "unresolved"], start + timedelta(days=1)) == {"school": 15}
    assert cache.load(["school"], start + timedelta(days=30)) == {}


def test_nearby_first_varsity_game_can_fill_a_sparse_weeks_highlight():
    args = ("Basketball - Varsity", "Graland", "Dec 9 2026", "4 PM", NAME, False, "basketball")
    game_under = Game(*args, drive_minutes=19)
    game_at_cutoff = Game(*args, drive_minutes=20)
    assert pick_email_highlights([game_under], is_middle_school=False) == [(game_under, "")]
    assert pick_email_highlights([game_at_cutoff], is_middle_school=False) == []
