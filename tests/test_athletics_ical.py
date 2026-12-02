import unittest
from unittest.mock import patch

from requests import Response
from requests.exceptions import ConnectionError

from sl_emails.ingest import athletics_ical
from sl_emails.services import signage_ingest
from sl_emails.services.signage_store import MemorySignageStore


def team_calendar(title, *events):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"X-WR-CALNAME:{title}"]
    for event in events:
        lines.extend(["BEGIN:VEVENT", *event, "END:VEVENT"])
    lines.append("END:VCALENDAR")
    response = Response()
    response.status_code = 200
    response._content = ("\r\n".join(lines) + "\r\n").encode()
    return response


class AthleticsCalendarTests(unittest.TestCase):
    @patch.object(athletics_ical, "TEAM_IDS", (146,))
    @patch.object(athletics_ical.requests, "get")
    def test_calendar_keeps_finalsite_ids_and_uses_denver_dates(self, get):
        get.return_value = team_calendar(
            "Boys' Basketball - 7th",
            (
                "UID:18868708@www.kentdenver.org",
                "DTSTART:20261203T013000Z",
                "SUMMARY:Boys' Basketball - 7th vs. Graland Country Day (Home)",
                "LOCATION:Bullard Gymnasium",
                "STATUS:CANCELLED",
            ),
            (
                "UID:19868708@www.kentdenver.org",
                "DTSTART;VALUE=DATE:20261203",
                "SUMMARY:Boys' Basketball - 7th vs. Colorado Academy (Away)",
            ),
        )

        games = athletics_ical.fetch_athletics_calendars("2026-12-02", "2026-12-02")

        self.assertEqual(len(games), 1)
        game = games[0]
        self.assertEqual(game.source_id, "athletics:18868708")
        self.assertEqual(game.date, "Dec 2 2026")
        self.assertEqual(game.time, "6:30 PM")
        self.assertEqual(game.opponent, "Graland Country Day")
        self.assertEqual(game.location, "Bullard Gymnasium")
        self.assertEqual(game.source_status, "CANCELLED")
        self.assertTrue(game.is_home)

    @patch.object(signage_ingest, "fetch_arts_events", return_value=[])
    @patch.object(athletics_ical, "TEAM_IDS", (146, 152))
    @patch.object(athletics_ical.requests, "get")
    def test_one_unavailable_feed_preserves_the_saved_snapshot(self, get, _arts):
        def team_response(url, **_):
            if url.endswith("/team_146.ics"):
                return team_calendar("Boys' Basketball - 7th")
            raise ConnectionError("feed unavailable")

        get.side_effect = team_response
        store = MemorySignageStore()
        existing = store.save_day("2026-12-02", {"metadata": {"prior_snapshot": True}})

        with self.assertRaisesRegex(signage_ingest.SignageSourceFetchError, "team 152 failed"):
            signage_ingest.refresh_signage_day(store, "2026-12-02")

        self.assertEqual(store.get_day("2026-12-02"), existing)
