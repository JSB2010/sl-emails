import unittest
from unittest.mock import patch

from sl_emails.services import weekly_ingest
from sl_emails.services.event_shapes import PosterEvent
from sl_emails.services.weekly_store import MemoryWeeklyEmailStore


def _game(*, time: str = "4:00 PM", location: str = "Main Gym", source_id: str = "athletics:111", status: str = "") -> PosterEvent:
    metadata = {"source_type": "game", "sport": "basketball"}
    if status:
        metadata["source_status"] = status
    return PosterEvent(
        title="Basketball - Varsity",
        subtitle="vs. Colorado Academy",
        date="2026-03-10",
        time=time,
        location=location,
        category="Basketball",
        source="athletics",
        badge="HOME",
        audiences=["upper-school"],
        team="Basketball - Varsity",
        opponent="Colorado Academy",
        is_home=True,
        metadata=metadata,
        source_id=source_id,
    )


class SourceRefreshMergeTests(unittest.TestCase):
    WEEK = "2026-03-09"

    def setUp(self):
        self.store = MemoryWeeklyEmailStore()

    def _refresh(self, events):
        with patch.object(weekly_ingest, "fetch_week_events", return_value=list(events)):
            return weekly_ingest.source_refresh_week(self.store, self.WEEK)

    def _edit_event(self, event_id, **fields):
        week = self.store.get_week(self.WEEK)
        events = [event.to_dict() for event in week.events]
        for event in events:
            if event["id"] == event_id:
                event.update(fields)
        self.store.save_week(self.WEEK, {"events": events})

    def test_refresh_keeps_hidden_status_and_description_across_source_time_change(self):
        created = self._refresh([_game(), _game(source_id="athletics:222", location="Field 2")])
        self.assertEqual(created.action, "created")
        first = created.week.events[0]
        self._edit_event(first.id, status="hidden", description="Senior Night")

        result = self._refresh([_game(time="5:30 PM"), _game(source_id="athletics:222", location="Field 2")])

        self.assertEqual(result.action, "refreshed")
        merged = next(event for event in result.week.events if event.source_id == "athletics:111")
        self.assertEqual(merged.id, first.id)
        self.assertEqual(merged.time_text, "5:30 PM")
        self.assertEqual(merged.status, "hidden")
        self.assertEqual(merged.description, "Senior Night")
        self.assertEqual(len(result.week.events), 2)
        time_changes = [item for item in result.changes["items"] if item["type"] == "time_changed"]
        self.assertEqual(len(time_changes), 1)
        self.assertEqual((time_changes[0]["before"], time_changes[0]["after"]), ("4:00 PM", "5:30 PM"))
        self.assertFalse(time_changes[0]["kept_edit"])
        self.assertEqual(result.changes["total"], 1)

    def test_staff_location_fix_survives_refresh_and_new_removed_status_changes_are_reported(self):
        created = self._refresh([_game(), _game(source_id="athletics:222")])
        self._edit_event(created.week.events[0].id, location="East Gym")
        deleted_id = next(event.id for event in self.store.get_week(self.WEEK).events if event.source_id == "athletics:222")
        week = self.store.get_week(self.WEEK)
        self.store.save_week(self.WEEK, {"events": [event.to_dict() for event in week.events if event.id != deleted_id]})

        result = self._refresh([
            _game(time="4:00PM", location="Main Gym", status="Postponed"),
            _game(source_id="athletics:222"),
            _game(source_id="athletics:333", time="6:00 PM"),
        ])

        by_source = {event.source_id: event for event in result.week.events}
        self.assertEqual(by_source["athletics:111"].location, "East Gym")
        self.assertEqual(by_source["athletics:111"].metadata["source_status"], "Postponed")
        self.assertNotIn("athletics:222", by_source)  # staff deleted it; stays deleted
        self.assertIn("athletics:333", by_source)
        counts = result.changes["counts"]
        self.assertEqual(counts["added"], 1)
        self.assertEqual(counts["status_changed"], 1)
        self.assertEqual(counts["time_changed"], 0)  # "4:00PM" vs "4:00 PM" is not a change

        removed = self._refresh([_game(source_id="athletics:333", time="6:00 PM")])
        gone = next(event for event in removed.week.events if event.source_id == "athletics:111")
        self.assertEqual(gone.status, "hidden")
        self.assertTrue(gone.metadata["removed_from_source"])
        self.assertEqual(removed.changes["counts"]["removed"], 1)


if __name__ == "__main__":
    unittest.main()
