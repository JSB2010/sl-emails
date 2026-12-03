import unittest
from unittest.mock import Mock, patch

from sl_emails.contracts.firestore_week_shape import (
    EMAIL_WEEKS_COLLECTION,
    EVENTS_SUBCOLLECTION,
    build_week_draft_document,
)
from sl_emails.ingest import firestore_drafts as ingest_firestore_drafts
from sl_emails.services.weekly_store import FirestoreWeeklyEmailStore
from tests.fixtures import FakeArtsEvent, FakeGame


class FakeSnapshot:
    def __init__(self, payload=None, *, exists=True):
        self._payload = payload or {}
        self.exists = exists

    def to_dict(self):
        return self._payload


class FakeEventsCollection:
    def __init__(self, documents):
        self._documents = [FakeSnapshot(document) for document in documents]

    def stream(self):
        return list(self._documents)


class FakeWeekDocument:
    def __init__(self, week_payload, event_payloads):
        self._week_payload = week_payload
        self._event_payloads = event_payloads

    def get(self):
        return FakeSnapshot(self._week_payload, exists=True)

    def collection(self, name):
        if name != EVENTS_SUBCOLLECTION:
            raise AssertionError(f"Unexpected collection: {name}")
        return FakeEventsCollection(self._event_payloads)


class FakeWeeksCollection:
    def __init__(self, week_payload, event_payloads):
        self._week_payload = week_payload
        self._event_payloads = event_payloads

    def document(self, week_id):
        if week_id != self._week_payload["start_date"]:
            return FakeWeekDocument({}, [])
        return FakeWeekDocument(self._week_payload, self._event_payloads)


class FakeFirestoreClient:
    def __init__(self, week_payload, event_payloads):
        self._week_payload = week_payload
        self._event_payloads = event_payloads

    def collection(self, name):
        if name != EMAIL_WEEKS_COLLECTION:
            raise AssertionError(f"Unexpected root collection: {name}")
        return FakeWeeksCollection(self._week_payload, self._event_payloads)


class FirestoreDraftTests(unittest.TestCase):
    def test_build_week_draft_document_normalizes_source_events(self):
        document = build_week_draft_document(
            start_date="2026-03-09",
            end_date="2026-03-15",
            events=[FakeArtsEvent(), FakeGame()],
            summary={"sportsGames": 1, "artsEvents": 1, "totalEvents": 2},
            run_context={"githubRunId": "12345", "githubSha": "abc123"},
            is_middle_school_game=lambda team: "middle school" in team.lower(),
            is_varsity_game=lambda team: "varsity" in team.lower(),
        )

        self.assertEqual(document["weekKey"], "2026-03-09")
        self.assertEqual(document["week"]["status"], "draft")
        self.assertEqual(document["week"]["start_date"], "2026-03-09")
        self.assertEqual(document["week"]["source_summary"]["totalEvents"], 2)
        self.assertEqual(document["week"]["delivery"]["mode"], "default")
        self.assertEqual(document["week"]["delivery"]["send_on"], "2026-03-08")
        self.assertEqual(document["week"]["copy_overrides"]["hero_text"], "")
        self.assertEqual(len(document["events"]), 2)
        self.assertEqual(document["events"][0]["audiences"], ["middle-school"])
        self.assertEqual(document["events"][0]["source"], "athletics")
        self.assertEqual(document["events"][0]["kind"], "game")
        self.assertEqual(document["events"][1]["source"], "arts")
        self.assertEqual(document["events"][1]["badge"], "EVENT")
        self.assertEqual(document["events"][1]["kind"], "event")

    def test_ingest_document_round_trips_through_backend_firestore_store(self):
        document = build_week_draft_document(
            start_date="2026-03-09",
            end_date="2026-03-15",
            events=[FakeArtsEvent(), FakeGame()],
            summary={"sportsGames": 1, "artsEvents": 1, "totalEvents": 2},
            run_context={"githubRunId": "12345", "githubSha": "abc123"},
            is_middle_school_game=lambda team: "middle school" in team.lower(),
            is_varsity_game=lambda team: "varsity" in team.lower(),
        )

        store = FirestoreWeeklyEmailStore()
        store._client = FakeFirestoreClient(document["week"], document["events"])

        week = store.get_week("2026-03-09")

        assert week is not None
        self.assertEqual(week.start_date, "2026-03-09")
        self.assertEqual(week.end_date, "2026-03-15")
        self.assertEqual(week.status, "draft")
        self.assertEqual(len(week.events), 2)
        self.assertEqual(week.events[0].audiences, ["middle-school"])
        self.assertEqual(week.events[0].source, "athletics")
        self.assertEqual(week.events[1].source, "arts")
        self.assertEqual(week.events[1].kind, "event")
        self.assertFalse(week.approval["approved"])

    @patch("sl_emails.ingest.firestore_drafts.requests.post")
    def test_publish_creates_draft_and_events_in_one_commit(self, post):
        post.return_value.status_code = 200
        document = {"weekKey": "2026-03-09", "week": {"status": "draft"}, "events": [{"id": "game"}]}
        name = ingest_firestore_drafts.create_week_draft(
            document=document, access_token="local-test", project_id="test-project"
        )
        post.assert_called_once()
        writes = post.call_args.kwargs["json"]["writes"]
        self.assertTrue(post.call_args.args[0].endswith("/documents:commit"))
        self.assertEqual([w["update"]["name"] for w in writes], [name, f"{name}/events/game"])
        self.assertEqual([w["currentDocument"] for w in writes], [{"exists": False}, {"exists": False}])
        post.return_value.status_code = 409
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            ingest_firestore_drafts.create_week_draft(
                document=document, access_token="local-test", project_id="test-project"
            )


if __name__ == "__main__":
    unittest.main()
