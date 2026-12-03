import unittest
from unittest.mock import patch

from requests import Response
from requests.exceptions import ConnectionError

from sl_emails.ingest import athletics_ical
from sl_emails.services import signage_ingest
from sl_emails.services.signage_store import MemorySignageStore
from sl_emails.signage.generate_signage import event_row_html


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

    @patch.object(athletics_ical, "TEAM_IDS", (151,))
    @patch.object(athletics_ical.requests, "get")
    def test_date_only_postponement_stays_visible_without_promoting_a_start_time(self, get):
        title = "Boys' Basketball - Varsity"
        get.return_value = team_calendar(title, (
            "UID:19305332@www.kentdenver.org",
            "DTSTART;VALUE=DATE:20261205",
            f"SUMMARY:{title} vs. Roosevelt POSTPONED (Home)",
        ))
        with patch.object(signage_ingest, "fetch_arts_events", return_value=[]):
            result = signage_ingest.refresh_signage_day(MemorySignageStore(), "2026-12-05")

        event = result.day.poster_events()[0]
        self.assertEqual(event.source_id, "athletics:19305332")
        self.assertEqual(event.opponent, "Roosevelt")
        self.assertEqual(event.time, "TBA")
        self.assertTrue(event.is_home)
        row = event_row_html(event)
        self.assertIn(">Postponed</span>", row)
        self.assertIn(">TBA</p>", row)

    @patch.object(athletics_ical, "TEAM_IDS", (151,))
    @patch.object(athletics_ical.requests, "get")
    def test_an_empty_feed_cannot_erase_a_verified_board_without_confirmation(self, get):
        title = "Boys' Basketball - Varsity"
        scheduled = team_calendar(title, (
            "UID:19244759@www.kentdenver.org", "DTSTART:20261216T180000", f"SUMMARY:{title} vs. Monarch (Away)",
        ))
        empty = team_calendar(title)
        get.side_effect = [scheduled, empty, empty]
        store = MemorySignageStore()
        with patch.object(signage_ingest, "fetch_arts_events", return_value=[]):
            previous = signage_ingest.refresh_signage_day(store, "2026-12-17")
            with self.assertRaisesRegex(signage_ingest.SignageSourceFetchError, "games disappeared"):
                signage_ingest.refresh_signage_day(store, "2026-12-17")
            self.assertEqual(store.get_day("2026-12-17"), previous.day)
            confirmed = signage_ingest.refresh_signage_day(store, "2026-12-17", confirm_missing=True)
        self.assertEqual(previous.day.events[0].end_date, "2026-12-17")
        self.assertEqual(previous.day.events[0].time, "TBA")
        self.assertEqual(confirmed.day.events, [])

    @patch.object(athletics_ical, "sleep")
    @patch.object(athletics_ical.requests, "get")
    def test_bounded_retry_for_503_and_no_retry_for_forbidden(self, get, sleep):
        unavailable = Response()
        unavailable.status_code = 503
        good = team_calendar("Boys' Basketball - Varsity")
        get.side_effect = [unavailable, good]
        self.assertIs(athletics_ical.get_team_response("https://example.test/feed.ics"), good)
        sleep.assert_called_once_with(0.5)
        get.reset_mock()
        unavailable.status_code = 403
        get.side_effect = [unavailable, good]
        self.assertIs(athletics_ical.get_team_response("https://example.test/feed.ics"), unavailable)
        get.assert_called_once()
