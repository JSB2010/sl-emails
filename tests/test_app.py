import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from google.api_core.exceptions import ServiceUnavailable

from sl_emails.services import signage_ingest
from sl_emails.services.activity_log import MemoryActivityLogStore
from sl_emails.services.admin_settings import MemoryAdminSettingsStore
from sl_emails.services.event_shapes import PosterEvent, SourceFetchStatus, WeekEventsFetchResult
from sl_emails.services.gemini_copy import GeminiCopyError
from sl_emails.services.request_store import MemoryEventRequestStore
from sl_emails.services.signage_store import MemorySignageStore
from sl_emails.services import weekly_ingest
from sl_emails.services.weekly_store import MemoryWeeklyEmailStore
from sl_emails.web import create_app
from sl_emails.web.request_protection import PublicRequestProtector
from sl_emails.web import support as web_support


class _FailingReviewRequestStore(MemoryEventRequestStore):
    def review_request(self, *args, **kwargs):
        raise RuntimeError("review storage unavailable")


class _FailingActivityLogStore(MemoryActivityLogStore):
    def log(self, *args, **kwargs):
        raise RuntimeError("activity storage unavailable")


class _MetadataFailingWeeklyStore(MemoryWeeklyEmailStore):
    def update_week_metadata(self, week_id, metadata):
        raise RuntimeError("week metadata unavailable")


class _RuntimeFailingRequestStore(MemoryEventRequestStore):
    def list_requests(self, week_id):
        raise RuntimeError("request storage unavailable")


class _FakeManualSendResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"ok": True}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _LegacyRequestStore:
    def __init__(self):
        self._store = MemoryEventRequestStore()

    def submit_request(self, payload):
        return self._store.submit_request(payload)

    def list_requests(self, week_id):
        return self._store.list_requests(week_id)

    def get_request(self, week_id, request_id):
        return self._store.get_request(week_id, request_id)

    def review_request(self, week_id, request_id, **kwargs):
        return self._store.review_request(week_id, request_id, **kwargs)


class AppApiTests(unittest.TestCase):
    def setUp(self):
        signage_store = MemorySignageStore()
        signage_store.save_day(
            "2026-03-23",
            {
                "events": [
                    {
                        "title": "Varsity Soccer",
                        "subtitle": "vs. Front Range",
                        "date": "2026-03-23",
                        "time": "4:00 PM",
                        "location": "Main Field",
                        "category": "Soccer",
                        "source": "athletics",
                        "badge": "HOME",
                        "priority": 4,
                        "accent": "#0066ff",
                        "audiences": ["upper-school"],
                        "team": "Varsity Soccer",
                        "opponent": "Front Range",
                        "is_home": True,
                        "metadata": {"source_type": "game", "sport": "soccer"},
                    }
                ],
                "source_summary": {"athletics_events": 1, "arts_events": 0, "total_events": 1},
                "metadata": {},
            },
        )
        signage_store.save_day(
            "2026-04-02",
            {
                "events": [
                    {
                        "title": "Spring Play",
                        "subtitle": "Theater",
                        "date": "2026-04-02",
                        "time": "7:00 PM",
                        "location": "Richards Hall",
                        "category": "Theater",
                        "source": "arts",
                        "badge": "EVENT",
                        "priority": 4,
                        "accent": "#A11919",
                        "audiences": ["upper-school"],
                        "team": "Spring Play",
                        "opponent": "",
                        "is_home": True,
                        "metadata": {"source_type": "arts"},
                    }
                ],
                "source_summary": {"athletics_events": 0, "arts_events": 1, "total_events": 1},
                "metadata": {},
            },
        )
        app = create_app(
            {
                "TESTING": True,
                "SESSION_COOKIE_SECURE": False,
                "SIGNAGE_STORE": signage_store,
                "EMAILS_STORE": MemoryWeeklyEmailStore(),
                "EMAILS_REQUEST_STORE": MemoryEventRequestStore(),
                "EMAILS_SETTINGS_STORE": MemoryAdminSettingsStore(),
                "EMAILS_ACTIVITY_STORE": MemoryActivityLogStore(),
            }
        )
        self.client = app.test_client()
        self.login_as()

    def login_as(self, email: str = "appdev@kentdenver.org", name: str = "App Dev") -> None:
        with self.client.session_transaction() as session:
            session["auth_user"] = {"email": email, "name": name}

    def logout(self) -> None:
        with self.client.session_transaction() as session:
            session.clear()

    @patch.object(web_support, "today_in_timezone")
    @patch.object(web_support, "_seconds_until_next_signage_midnight")
    def test_signage_route_serves_firestore_snapshot(self, mock_ttl, mock_today):
        mock_ttl.return_value = 43200
        mock_today.return_value = weekly_ingest.iso_to_date("2026-03-23")
        response = self.client.get("/signage")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Today's Events", response.get_data(as_text=True))
        self.assertIn("Varsity Soccer", response.get_data(as_text=True))
        self.assertIn('http-equiv="refresh" content="120"', response.get_data(as_text=True))
        self.assertEqual(response.headers.get("Cache-Control"), "public, max-age=120, s-maxage=120")

    def test_signage_route_accepts_testing_date_override(self):
        response = self.client.get("/signage?date=2026-04-02")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Thursday, April 02, 2026", response.get_data(as_text=True))
        self.assertIn("Spring Play", response.get_data(as_text=True))
        self.assertEqual(response.headers.get("Cache-Control"), "no-store, max-age=0")

    def test_automation_health_requires_a_fresh_midnight_write_and_sunday_draft(self):
        app = self.client.application
        signage_store = app.config["SIGNAGE_STORE"]
        weekly_store = app.config["EMAILS_STORE"]
        sunday = datetime(2026, 12, 6, 10, tzinfo=ZoneInfo("America/Denver"))
        signage_store.save_day("2026-12-06", {"metadata": {"scheduled_refresh_at": "2026-12-06T02:00:00Z"}})
        with patch("sl_emails.web.routes.signage._signage_now", return_value=sunday):
            late = self.client.get("/healthz/automation")
            self.assertEqual(late.status_code, 503)
            self.assertEqual(late.get_json()["checks"], {"signage": "late", "sunday_draft": "late"})
            self.assertEqual(late.headers["Cache-Control"], "no-store")
            signage_store.update_day_metadata("2026-12-06", {"scheduled_refresh_at": "2026-12-06T07:38:00Z"})
            weekly_store.save_week("2026-12-07", {"events": []})
            self.assertEqual(self.client.get("/healthz/automation").get_json()["checks"]["sunday_draft"], "late")
            weekly_store.update_week_metadata("2026-12-07", {"scheduled_ingest": {
                "status": "success", "actor": "google-apps-script", "occurred_at": "2026-12-06T15:40:00Z",
            }})
            ready = self.client.get("/healthz/automation")
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.get_json()["checks"], {"signage": "ready", "sunday_draft": "ready"})

    def test_signage_route_rejects_invalid_testing_date_override(self):
        response = self.client.get("/signage?date=2026-04-31")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_data(as_text=True), "Invalid signage preview date. Use YYYY-MM-DD.")
        self.assertEqual(response.headers.get("Cache-Control"), "no-store, max-age=0")

    @patch.object(web_support, "today_in_timezone")
    def test_signage_route_retries_missing_snapshot_and_recovers(self, mock_today):
        mock_today.return_value = weekly_ingest.iso_to_date("2026-04-03")
        response = self.client.get("/signage")

        self.assertEqual(response.status_code, 404)
        self.assertIn('http-equiv="refresh" content="120"', response.get_data(as_text=True))
        self.assertIn("Waiting for today's events", response.get_data(as_text=True))
        self.assertNotIn("<dt>Total Events</dt>", response.get_data(as_text=True))
        self.assertIn('datetime="2026-04-03"', response.get_data(as_text=True))
        self.assertEqual(response.headers.get("Cache-Control"), "no-store, max-age=0")

        signage_store = self.client.application.config["SIGNAGE_STORE"]
        signage_store.save_day("2026-04-03", {"events": []})
        recovered = self.client.get("/signage")
        self.assertEqual(recovered.status_code, 200)
        self.assertIn("Friday, April 03, 2026", recovered.get_data(as_text=True))

    @patch.object(web_support, "today_in_timezone")
    @patch.object(web_support, "_signage_now")
    def test_signage_route_serves_previous_day_during_rollover_grace_window(self, mock_now, mock_today):
        mock_today.return_value = weekly_ingest.iso_to_date("2026-04-03")
        mock_now.return_value = datetime(2026, 4, 3, 0, 15, tzinfo=ZoneInfo("America/Denver"))
        response = self.client.get("/signage")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Today's Events", response.get_data(as_text=True))
        self.assertIn("Spring Play", response.get_data(as_text=True))
        self.assertIn("Thursday, April 02, 2026", response.get_data(as_text=True))
        self.assertEqual(response.headers.get("Cache-Control"), "public, max-age=120, s-maxage=120")

    @patch.object(web_support, "today_in_timezone")
    @patch.object(web_support, "_signage_now")
    def test_signage_route_does_not_serve_previous_day_after_rollover_grace_window(self, mock_now, mock_today):
        mock_today.return_value = weekly_ingest.iso_to_date("2026-04-03")
        mock_now.return_value = datetime(2026, 4, 3, 6, 0, tzinfo=ZoneInfo("America/Denver"))
        response = self.client.get("/signage")

        self.assertEqual(response.status_code, 404)
        self.assertIn('http-equiv="refresh" content="120"', response.get_data(as_text=True))
        self.assertEqual(response.headers.get("Cache-Control"), "no-store, max-age=0")

    @patch.object(web_support, "today_in_timezone")
    @patch.object(web_support, "_signage_now")
    def test_signage_route_returns_503_when_rollover_fallback_lookup_fails(self, mock_now, mock_today):
        mock_today.return_value = weekly_ingest.iso_to_date("2026-04-03")
        mock_now.return_value = datetime(2026, 4, 3, 0, 15, tzinfo=ZoneInfo("America/Denver"))
        signage_store = self.client.application.config["SIGNAGE_STORE"]
        with patch.object(signage_store, "get_day", side_effect=[None, ServiceUnavailable("signage unavailable")]):
            response = self.client.get("/signage")

        self.assertEqual(response.status_code, 503)
        self.assertIn('http-equiv="refresh" content="120"', response.get_data(as_text=True))
        self.assertEqual(response.headers.get("Cache-Control"), "no-store, max-age=0")

    def test_root_returns_plain_text_ok(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/plain")
        self.assertEqual(response.get_data(as_text=True), "OK")

    @patch.object(signage_ingest, "fetch_signage_events")
    def test_signage_refresh_endpoint_creates_and_refreshes_day_snapshot(self, mock_fetch_signage_events):
        mock_fetch_signage_events.return_value = [
            PosterEvent(
                title="Spring Concert",
                subtitle="Music",
                date="2026-03-24",
                time="7:00 PM",
                location="PAC",
                category="Music",
                source="arts",
                badge="EVENT",
                priority=4,
                accent="#A11919",
                audiences=["upper-school"],
                team="Spring Concert",
                metadata={"source_type": "arts"},
            )
        ]

        self.client.application.config["EMAILS_AUTOMATION_KEY"] = ""
        forbidden = self.client.post("/api/signage/automation/days/2026-03-24/refresh")
        self.assertEqual(forbidden.status_code, 503)

        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"

        invalid = self.client.post(
            "/api/signage/automation/days/2026-03-24/refresh",
            headers={"X-Automation-Key": "wrong-key"},
        )
        self.assertEqual(invalid.status_code, 403)

        created = self.client.post(
            "/api/signage/automation/days/2026-03-24/refresh",
            headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
        )
        self.assertEqual(created.status_code, 200)
        created_payload = created.get_json()
        assert created_payload is not None
        self.assertEqual(created_payload["action"], "created")
        self.assertEqual(created_payload["reason"], "created_from_sources")
        self.assertEqual(created_payload["source_summary"]["arts_events"], 1)
        self.assertEqual(created_payload["day"]["metadata"]["ingest"]["actor"], "google-apps-script")
        self.assertEqual(created_payload["day"]["metadata"]["ingest"]["action"], "created")

        refreshed = self.client.post(
            "/api/signage/automation/days/2026-03-24/refresh",
            headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
        )
        self.assertEqual(refreshed.status_code, 200)
        refreshed_payload = refreshed.get_json()
        assert refreshed_payload is not None
        self.assertEqual(refreshed_payload["action"], "refreshed")
        self.assertEqual(refreshed_payload["reason"], "replaced_existing_snapshot")
        self.assertEqual(refreshed_payload["day"]["metadata"]["ingest"]["action"], "refreshed")

    @patch.object(signage_ingest, "fetch_signage_events")
    def test_local_signage_refresh_endpoint_creates_snapshot_in_testing(self, mock_fetch_signage_events):
        mock_fetch_signage_events.return_value = [
            PosterEvent(
                title="April Preview Game",
                subtitle="vs. Valor",
                date="2026-04-02",
                time="4:30 PM",
                location="Main Field",
                category="Soccer",
                source="athletics",
                badge="HOME",
                priority=4,
                accent="#0066ff",
                audiences=["upper-school"],
                team="April Preview Game",
                opponent="Valor",
                is_home=True,
                metadata={"source_type": "game", "sport": "soccer"},
            )
        ]

        response = self.client.post("/api/signage/local/days/2026-04-02/refresh")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["action"], "refreshed")
        self.assertEqual(payload["day_id"], "2026-04-02")
        self.assertEqual(payload["day"]["metadata"]["ingest"]["actor"], "local-dev")
        self.assertEqual(payload["day"]["events"][0]["title"], "April Preview Game")

    def test_local_signage_refresh_endpoint_is_not_available_outside_local_dev(self):
        with patch("sl_emails.web.routes.signage_api.is_local_dev_or_testing", return_value=False):
            response = self.client.post("/api/signage/local/days/2026-04-02/refresh")

        self.assertEqual(response.status_code, 404)

    def test_signage_refresh_endpoints_return_400_and_503_for_route_level_errors(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"

        with patch("sl_emails.web.routes.signage_api.refresh_signage_day", side_effect=ValueError("bad date")):
            response = self.client.post(
                "/api/signage/automation/days/2026-04-02/refresh",
                headers={"X-Automation-Key": "secret-key"},
            )
        self.assertEqual(response.status_code, 400)

        with patch("sl_emails.web.routes.signage_api.refresh_signage_day", side_effect=RuntimeError("signage unavailable")):
            response = self.client.post(
                "/api/signage/automation/days/2026-04-02/refresh",
                headers={"X-Automation-Key": "secret-key"},
            )
        self.assertEqual(response.status_code, 503)

        with patch("sl_emails.web.routes.signage_api.refresh_signage_day", side_effect=ValueError("bad date")):
            response = self.client.post("/api/signage/local/days/2026-04-02/refresh")
        self.assertEqual(response.status_code, 400)

        with patch("sl_emails.web.routes.signage_api.refresh_signage_day", side_effect=RuntimeError("signage unavailable")):
            response = self.client.post("/api/signage/local/days/2026-04-02/refresh")
        self.assertEqual(response.status_code, 503)

        with patch(
            "sl_emails.web.routes.signage_api.refresh_signage_day",
            side_effect=signage_ingest.SignageSourceFetchError(
                "source failed",
                source_health=[{"source": "athletics", "ok": False}],
            ),
        ):
            response = self.client.post("/api/signage/local/days/2026-04-02/refresh")
        self.assertEqual(response.status_code, 503)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("source_health", payload)

    def test_emails_route_requires_login_when_unauthenticated(self):
        self.logout()
        response = self.client.get("/emails")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login?next=/emails", response.headers["Location"])

    def test_login_route_serves_sign_in_ui(self):
        self.logout()
        response = self.client.get("/login")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Admin Sign-In", response.get_data(as_text=True))
        self.assertEqual(self.client.application.config["SESSION_COOKIE_NAME"], "__session")

    def test_create_app_requires_runtime_configuration_outside_testing(self):
        with self.assertRaises(RuntimeError):
            create_app(
                {
                    "SECRET_KEY": "",
                    "EMAILS_AUTOMATION_KEY": "",
                    "GOOGLE_OAUTH_CLIENT_ID": "",
                    "GOOGLE_OAUTH_CLIENT_SECRET": "",
                    "GOOGLE_OAUTH_CALLBACK_URL": "",
                }
            )

    def test_create_app_local_dev_allows_http_callback_defaults(self):
        app = create_app(
            {
                "EMAILS_LOCAL_DEV": "1",
                "SECRET_KEY": "local-dev-secret",
                "EMAILS_AUTOMATION_KEY": "local-dev-automation-key",
                "GOOGLE_OAUTH_CLIENT_ID": "client-id",
                "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret",
            }
        )

        self.assertFalse(app.config["SESSION_COOKIE_SECURE"])
        self.assertEqual(app.config["PREFERRED_URL_SCHEME"], "http")

    def test_emails_route_serves_review_ui(self):
        response = self.client.get("/emails")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Weekly Email Review", body)
        self.assertIn("__EMAIL_REVIEW_DEFAULTS__", body)
        self.assertIn('id="event-search"', body)
        self.assertIn('id="event-source-filter"', body)
        self.assertIn('id="event-visibility-filter"', body)
        self.assertIn("System Status", body)

    def test_emails_route_honors_week_query_parameter(self):
        self.logout()
        response = self.client.get("/emails?week=2026-03-09")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login?next=/emails?week=2026-03-09", response.headers["Location"])

        self.login_as()
        response = self.client.get("/emails?week=2026-03-09")

        self.assertEqual(response.status_code, 200)
        self.assertIn('"weekId": "2026-03-09"', response.get_data(as_text=True))

    def test_emails_route_normalizes_non_monday_week_query_parameter(self):
        response = self.client.get("/emails?week=2026-03-11")

        self.assertEqual(response.status_code, 200)
        self.assertIn('"weekId": "2026-03-09"', response.get_data(as_text=True))

    def test_public_request_page_is_available_without_login(self):
        self.logout()

        response = self.client.get("/request")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Request an event for the weekly sports emails.", body)
        self.assertIn('id="request-form"', body)
        self.assertIn("Food Drive", body)
        self.assertIn('name="sport_category"', body)

    def test_public_request_submission_routes_to_review_week(self):
        self.logout()

        response = self.client.post(
            "/api/emails/requests",
            json={
                "title": "Robotics Night",
                "start_date": "2026-03-11",
                "end_date": "2026-03-11",
                "time_text": "6:00 PM",
                "location": "Innovation Lab",
                "category": "STEM",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            },
        )

        self.assertEqual(response.status_code, 201)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["request"]["status"], "pending")
        self.assertEqual(payload["request"]["week_id"], "2026-03-09")
        self.assertIn("March 9", payload["week_label"])
        self.assertIn("2026", payload["week_label"])
        self.assertTrue(payload["request"]["metadata"]["submission"]["ip_hash"])
        self.assertTrue(payload["request"]["metadata"]["submission"]["user_agent_hash"])

    def test_public_request_submission_returns_400_and_503_for_store_failures(self):
        self.logout()

        bad_request = self.client.post(
            "/api/emails/requests",
            json={
                "title": "",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            },
        )
        self.assertEqual(bad_request.status_code, 400)

        class _FailingSubmitStore(MemoryEventRequestStore):
            def submit_request(self, payload):
                raise RuntimeError("request storage unavailable")

        self.client.application.config["EMAILS_REQUEST_STORE"] = _FailingSubmitStore()
        unavailable = self.client.post(
            "/api/emails/requests",
            json={
                "title": "Robotics Night",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            },
        )
        self.assertEqual(unavailable.status_code, 503)
        self.client.application.config["EMAILS_REQUEST_STORE"] = MemoryEventRequestStore()

    def test_public_request_submission_blocks_honeypot_payloads(self):
        self.logout()

        response = self.client.post(
            "/api/emails/requests",
            json={
                "title": "Robotics Night",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
                "website": "https://spam.example.test",
            },
        )

        self.assertEqual(response.status_code, 400)

    def test_public_request_submission_rate_limits_repeat_attempts(self):
        self.logout()
        self.client.application.config["EMAILS_REQUEST_PROTECTOR"] = PublicRequestProtector(max_attempts=1, window_seconds=3600)

        first = self.client.post(
            "/api/emails/requests",
            json={
                "title": "Robotics Night",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            },
        )
        second = self.client.post(
            "/api/emails/requests",
            json={
                "title": "Second Robotics Night",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            },
        )

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 429)

    def test_non_allowlisted_user_is_redirected_to_access_denied(self):
        self.logout()
        self.login_as(email="outsider@kentdenver.org", name="Outside User")

        response = self.client.get("/emails")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/access-denied")

    def test_healthcheck(self):
        response = self.client.get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ok": True})

    def test_activity_log_failures_do_not_break_successful_mutations(self):
        self.client.application.config["EMAILS_ACTIVITY_STORE"] = _FailingActivityLogStore()

        response = self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "events": [],
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["week"]["week_id"], "2026-03-09")

    def test_activity_api_returns_recent_week_activity(self):
        activity_store = self.client.application.config["EMAILS_ACTIVITY_STORE"]
        activity_store.log(
            event_type="scheduled_ingest",
            status="success",
            actor="google-apps-script",
            week_id="2026-03-09",
            message="Created draft",
            details={"reason": "created_from_sources"},
        )
        activity_store.log(
            event_type="send",
            status="success",
            actor="google-apps-script",
            week_id="2026-03-09",
            message="Marked sent",
            details={"state": "sent"},
        )

        response = self.client.get("/api/emails/weeks/2026-03-09/activity?limit=5")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(len(payload["activity"]), 2)
        self.assertEqual({item["event_type"] for item in payload["activity"]}, {"scheduled_ingest", "send"})

    def test_activity_api_validates_limit_and_handles_store_failure(self):
        bad_limit = self.client.get("/api/emails/weeks/2026-03-09/activity?limit=abc")
        self.assertEqual(bad_limit.status_code, 400)

        class _FailingActivityStore(MemoryActivityLogStore):
            def list_recent(self, *, week_id="", limit=20):
                raise RuntimeError("activity unavailable")

        self.client.application.config["EMAILS_ACTIVITY_STORE"] = _FailingActivityStore()
        unavailable = self.client.get("/api/emails/weeks/2026-03-09/activity?limit=5")
        self.assertEqual(unavailable.status_code, 503)
        self.client.application.config["EMAILS_ACTIVITY_STORE"] = MemoryActivityLogStore()

    def test_admin_api_requires_authentication(self):
        self.logout()

        response = self.client.get("/api/emails/weeks/2026-03-09")

        self.assertEqual(response.status_code, 401)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["error"], "Authentication required")
        self.assertIn("/login", payload["login_url"])

    def test_settings_bootstrap_and_update(self):
        response = self.client.get("/api/emails/settings")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(
            payload["settings"]["allowed_admin_emails"],
            ["appdev@kentdenver.org", "studentleader@kentdenver.org"],
        )
        self.assertEqual(payload["settings"]["sender_metadata"]["email_from_name"], "Student Leadership")
        self.assertEqual(payload["settings"]["sender_metadata"]["audience_recipients"]["middle_school"]["to"], "")

        update_response = self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": [
                    "appdev@kentdenver.org",
                    "studentleader@kentdenver.org",
                    "newadmin@kentdenver.org",
                ],
                "ops_notification_emails": [
                    "appdev@kentdenver.org",
                    "ops@kentdenver.org",
                ],
                "sender_metadata": {
                    "email_from_name": "KD Student Leadership",
                    "reply_to_email": "studentleader@kentdenver.org",
                    "timezone": "America/Denver",
                    "audience_recipients": {
                        "middle_school": {
                            "to": "middle@kentdenver.org",
                            "bcc": ["middle-bcc@kentdenver.org"],
                        },
                        "upper_school": {
                            "to": "upper@kentdenver.org",
                            "bcc": ["upper-bcc@kentdenver.org"],
                        },
                    },
                },
            },
        )

        self.assertEqual(update_response.status_code, 200)
        update_payload = update_response.get_json()
        assert update_payload is not None
        self.assertIn("newadmin@kentdenver.org", update_payload["settings"]["allowed_admin_emails"])
        self.assertEqual(
            update_payload["settings"]["ops_notification_emails"],
            ["appdev@kentdenver.org", "ops@kentdenver.org"],
        )
        self.assertEqual(update_payload["settings"]["sender_metadata"]["email_from_name"], "KD Student Leadership")
        self.assertEqual(
            update_payload["settings"]["sender_metadata"]["audience_recipients"]["middle_school"]["to"],
            "middle@kentdenver.org",
        )

    def test_settings_update_cannot_remove_current_user(self):
        response = self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": ["studentleader@kentdenver.org"],
                "ops_notification_emails": ["studentleader@kentdenver.org"],
                "sender_metadata": {
                    "email_from_name": "Student Leadership",
                    "reply_to_email": "studentleader@kentdenver.org",
                    "timezone": "America/Denver",
                    "audience_recipients": {
                        "middle_school": {"to": "middle@kentdenver.org", "bcc": []},
                        "upper_school": {"to": "upper@kentdenver.org", "bcc": []},
                    },
                },
            },
        )

        self.assertEqual(response.status_code, 400)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("cannot remove your own email", payload["error"].lower())

    def test_settings_update_rejects_invalid_email_and_sender_metadata(self):
        empty_admins_response = self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": [],
                "ops_notification_emails": ["ops@kentdenver.org"],
                "sender_metadata": {
                    "audience_recipients": {
                        "middle_school": {"to": "middle@kentdenver.org", "bcc": []},
                        "upper_school": {"to": "upper@kentdenver.org", "bcc": []},
                    },
                },
            },
        )
        self.assertEqual(empty_admins_response.status_code, 400)

        invalid_email_response = self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": ["not-an-email"],
                "ops_notification_emails": ["ops@kentdenver.org"],
                "sender_metadata": {
                    "audience_recipients": {
                        "middle_school": {"to": "middle@kentdenver.org", "bcc": []},
                        "upper_school": {"to": "upper@kentdenver.org", "bcc": []},
                    },
                },
            },
        )
        self.assertEqual(invalid_email_response.status_code, 400)

        invalid_sender_response = self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": ["appdev@kentdenver.org"],
                "ops_notification_emails": ["ops@kentdenver.org"],
                "sender_metadata": {
                    "audience_recipients": {
                        "middle_school": {"to": "", "bcc": []},
                        "upper_school": {"to": "upper@kentdenver.org", "bcc": []},
                    },
                },
            },
        )
        self.assertEqual(invalid_sender_response.status_code, 400)

    def test_settings_update_rejects_changes_when_only_one_admin_exists(self):
        first = self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": ["appdev@kentdenver.org"],
                "ops_notification_emails": ["ops@kentdenver.org"],
                "sender_metadata": {
                    "email_from_name": "Student Leadership",
                    "reply_to_email": "studentleader@kentdenver.org",
                    "timezone": "America/Denver",
                    "audience_recipients": {
                        "middle_school": {"to": "middle@kentdenver.org", "bcc": []},
                        "upper_school": {"to": "upper@kentdenver.org", "bcc": []},
                    },
                },
            },
        )
        self.assertEqual(first.status_code, 200)

        second = self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": ["appdev@kentdenver.org", "studentleader@kentdenver.org"],
                "ops_notification_emails": ["ops@kentdenver.org"],
                "sender_metadata": {
                    "email_from_name": "Student Leadership",
                    "reply_to_email": "studentleader@kentdenver.org",
                    "timezone": "America/Denver",
                    "audience_recipients": {
                        "middle_school": {"to": "middle@kentdenver.org", "bcc": []},
                        "upper_school": {"to": "upper@kentdenver.org", "bcc": []},
                    },
                },
            },
        )
        self.assertEqual(second.status_code, 400)
        payload = second.get_json()
        assert payload is not None
        self.assertIn("last allowed admin", payload["error"].lower())

    def test_automation_key_can_fetch_automation_settings(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        self.client.put(
            "/api/emails/settings",
            json={
                "allowed_admin_emails": ["appdev@kentdenver.org", "studentleader@kentdenver.org"],
                "ops_notification_emails": ["ops@kentdenver.org"],
                "sender_metadata": {
                    "email_from_name": "KD Student Leadership",
                    "reply_to_email": "studentleader@kentdenver.org",
                    "timezone": "America/Denver",
                    "audience_recipients": {
                        "middle_school": {"to": "middle@kentdenver.org", "bcc": ["middle-bcc@kentdenver.org"]},
                        "upper_school": {"to": "upper@kentdenver.org", "bcc": ["upper-bcc@kentdenver.org"]},
                    },
                },
            },
        )
        self.logout()

        response = self.client.get(
            "/api/emails/automation/settings",
            headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["config"]["admin_notification_emails"], ["ops@kentdenver.org"])
        self.assertEqual(payload["config"]["email_from_name"], "KD Student Leadership")
        self.assertEqual(payload["config"]["email_recipients"]["middle_school"]["to"], "middle@kentdenver.org")
        self.assertNotIn("automation_key", payload["config"])

    def test_automation_key_can_ping_backend_without_settings_payload(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        self.logout()

        response = self.client.get(
            "/api/emails/automation/ping",
            headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["status"], "pong")
        self.assertEqual(payload["service"], "sl-emails")
        self.assertEqual(payload["actor"], "google-apps-script")
        self.assertIn("checked_at", payload)

    def test_db_automation_key_is_preferred_over_legacy_env_key(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "legacy-key"
        settings_store = self.client.application.config["EMAILS_SETTINGS_STORE"]
        settings_store.update_settings(
            automation_metadata={
                "automation_key": "db-key",
                "apps_script_web_app_url": "https://script.google.com/macros/s/deployment/exec",
            },
            actor="admin-user",
        )
        self.logout()

        legacy_response = self.client.get(
            "/api/emails/automation/settings",
            headers={"X-Automation-Key": "legacy-key"},
        )
        db_response = self.client.get(
            "/api/emails/automation/settings",
            headers={"X-Automation-Key": "db-key"},
        )

        self.assertEqual(legacy_response.status_code, 403)
        self.assertEqual(db_response.status_code, 200)

    def test_request_review_routes_cover_404_409_and_runtime_failures(self):
        missing = self.client.post("/api/emails/weeks/2026-03-09/requests/missing/approve")
        self.assertEqual(missing.status_code, 404)

        store = self.client.application.config["EMAILS_REQUEST_STORE"]
        created = store.submit_request(
            {
                "title": "Community Night",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            }
        )
        store.review_request(created.week_id, created.request_id, decision="denied", reviewed_by="reviewer")

        conflict = self.client.post(f"/api/emails/weeks/{created.week_id}/requests/{created.request_id}/approve")
        self.assertEqual(conflict.status_code, 409)

        runtime_store = _RuntimeFailingRequestStore()
        created_runtime = runtime_store.submit_request(
            {
                "title": "Robotics Night",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            }
        )
        self.client.application.config["EMAILS_REQUEST_STORE"] = runtime_store
        runtime_response = self.client.get(f"/api/emails/weeks/{created_runtime.week_id}/requests")
        self.assertEqual(runtime_response.status_code, 503)
        self.client.application.config["EMAILS_REQUEST_STORE"] = store

    def test_preview_ai_copy_sender_output_and_automation_activity_errors(self):
        preview_missing = self.client.post("/api/emails/weeks/2026-03-09/preview")
        self.assertEqual(preview_missing.status_code, 404)

        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )

        with patch("sl_emails.web.routes.emails_api.build_weekly_email_outputs", side_effect=RuntimeError("render failed")):
            preview_failed = self.client.post("/api/emails/weeks/2026-03-09/preview")
        self.assertEqual(preview_failed.status_code, 503)

        with patch("sl_emails.web.routes.emails_api.generate_week_copy", side_effect=GeminiCopyError("gemini unavailable")):
            ai_failed = self.client.post("/api/emails/weeks/2026-03-09/ai-copy")
        self.assertEqual(ai_failed.status_code, 503)

        invalid_audience = self.client.get("/api/emails/weeks/2026-03-09/sender-output?audience=bad-audience")
        self.assertEqual(invalid_audience.status_code, 400)

        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        missing_fields = self.client.post(
            "/api/emails/automation/weeks/2026-03-09/activity",
            headers={"X-Automation-Key": "secret-key"},
            json={"event_type": "", "status": ""},
        )
        self.assertEqual(missing_fields.status_code, 400)

    def test_scheduled_ingest_does_not_create_week_when_source_fetch_fails(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        failed_fetch = WeekEventsFetchResult(
            events=[],
            source_statuses=[
                SourceFetchStatus(source="athletics", ok=False, event_count=0, error="athletics source unavailable", fetched_at="2026-03-08T15:00:00Z"),
                SourceFetchStatus(source="arts", ok=True, event_count=0, error="", fetched_at="2026-03-08T15:00:00Z"),
            ],
        )

        with patch.object(weekly_ingest, "fetch_week_events", return_value=failed_fetch):
            response = self.client.post(
                "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
                headers={"X-Automation-Key": "secret-key"},
            )

        self.assertEqual(response.status_code, 503)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("source_health", payload)
        self.assertIsNone(self.client.application.config["EMAILS_STORE"].get_week("2026-03-09"))

    def test_zero_event_ingest_succeeds_when_sources_are_healthy(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        empty_fetch = WeekEventsFetchResult(
            events=[],
            source_statuses=[
                SourceFetchStatus(source="athletics", ok=True, event_count=0, error="", fetched_at="2026-03-08T15:00:00Z"),
                SourceFetchStatus(source="arts", ok=True, event_count=0, error="", fetched_at="2026-03-08T15:00:00Z"),
            ],
        )

        with patch.object(weekly_ingest, "fetch_week_events", return_value=empty_fetch):
            response = self.client.post(
                "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
                headers={"X-Automation-Key": "secret-key"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["source_summary"]["total_events"], 0)
        self.assertEqual(len(payload["source_health"]), 2)
        self.assertEqual(len(payload["week"]["events"]), 0)

    def test_source_refresh_failure_does_not_overwrite_existing_week(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "events": [
                    {
                        "id": "existing-event",
                        "source": "custom",
                        "kind": "event",
                        "title": "Keep Me",
                        "start_date": "2026-03-11",
                        "end_date": "2026-03-11",
                        "time_text": "All Day",
                        "location": "Campus",
                        "category": "Community",
                        "audiences": ["middle-school", "upper-school"],
                    }
                ],
            },
        )

        failed_fetch = WeekEventsFetchResult(
            events=[],
            source_statuses=[
                SourceFetchStatus(source="athletics", ok=True, event_count=0, error="", fetched_at="2026-03-08T15:00:00Z"),
                SourceFetchStatus(source="arts", ok=False, event_count=0, error="arts calendar timeout", fetched_at="2026-03-08T15:00:00Z"),
            ],
        )

        with patch.object(weekly_ingest, "fetch_week_events", return_value=failed_fetch):
            response = self.client.post("/api/emails/weeks/2026-03-09/source-refresh")

        self.assertEqual(response.status_code, 503)
        week = self.client.application.config["EMAILS_STORE"].get_week("2026-03-09")
        assert week is not None
        self.assertEqual([event.title for event in week.events], ["Keep Me"])
        self.assertEqual(week.metadata["manual_refresh"]["status"], "failed")

    def test_source_refresh_cannot_release_in_progress_or_completed_sends(self):
        week_id = "2026-03-09"
        store = self.client.application.config["EMAILS_STORE"]
        store.save_week(week_id, {"events": []})
        store.approve_week(week_id, "reviewer")
        store.claim_week_send(week_id, "sender")

        with patch.object(weekly_ingest, "fetch_week_events") as fetch:
            for sent in (False, True):
                if sent:
                    store.mark_week_sent(week_id, "sender")
                before = store.get_week(week_id)
                response = self.client.post(f"/api/emails/weeks/{week_id}/source-refresh")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(store.get_week(week_id).sent, before.sent)
            fetch.assert_not_called()

    def test_source_refresh_does_not_undo_send_claim_during_fetch(self):
        week_id = "2026-03-09"
        store = self.client.application.config["EMAILS_STORE"]
        store.save_week(week_id, {"events": []})
        store.approve_week(week_id, "reviewer")

        def fetch(*args, **kwargs):
            store.claim_week_send(week_id, "sender")
            return []

        with patch.object(weekly_ingest, "fetch_week_events", side_effect=fetch):
            response = self.client.post(f"/api/emails/weeks/{week_id}/source-refresh")

        self.assertEqual(response.status_code, 409)
        self.assertTrue(store.get_week(week_id).sent["sending"])

    def test_production_source_check_uses_an_isolated_draft(self):
        week_id = "2026-12-07"
        app = self.client.application
        app.config["EMAILS_AUTOMATION_KEY"] = "test-source-check"
        path = f"/api/emails/automation/weeks/{week_id}/source-check"
        self.assertEqual(self.client.get(path).status_code, 403)
        with patch.object(weekly_ingest, "fetch_week_events", return_value=[]):
            response = self.client.get(path, headers={"X-Automation-Key": "test-source-check"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.get_json()["audience_occurrences"]), {"middle-school", "upper-school"})
        self.assertIsNone(app.config["EMAILS_STORE"].get_week(week_id))

    def test_signage_refresh_failure_does_not_blank_existing_day(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        failed_fetch = WeekEventsFetchResult(
            events=[],
            source_statuses=[
                SourceFetchStatus(source="athletics", ok=False, event_count=0, error="athletics source unavailable", fetched_at="2026-03-24T06:00:00Z"),
                SourceFetchStatus(source="arts", ok=True, event_count=1, error="", fetched_at="2026-03-24T06:00:00Z"),
            ],
        )

        with patch.object(signage_ingest, "fetch_signage_events", return_value=failed_fetch):
            response = self.client.post(
                "/api/signage/automation/days/2026-03-23/refresh",
                headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
            )

        self.assertEqual(response.status_code, 503)
        day = self.client.application.config["SIGNAGE_STORE"].get_day("2026-03-23")
        assert day is not None
        self.assertEqual(day.events[0].title, "Varsity Soccer")
        self.assertEqual(day.metadata["ingest"]["status"], "failed")

    def test_metadata_update_failures_do_not_break_successful_ingest(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        self.client.application.config["EMAILS_STORE"] = _MetadataFailingWeeklyStore()
        success_fetch = WeekEventsFetchResult(
            events=[],
            source_statuses=[
                SourceFetchStatus(source="athletics", ok=True, event_count=0, error="", fetched_at="2026-03-08T15:00:00Z"),
                SourceFetchStatus(source="arts", ok=True, event_count=0, error="", fetched_at="2026-03-08T15:00:00Z"),
            ],
        )

        with patch.object(weekly_ingest, "fetch_week_events", return_value=success_fetch):
            response = self.client.post(
                "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
                headers={"X-Automation-Key": "secret-key"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["action"], "created")

    @patch.object(weekly_ingest, "fetch_week_events")
    def test_scheduled_ingest_creates_week_then_skips_existing_draft(self, mock_fetch_week_events):
        mock_fetch_week_events.return_value = [
            PosterEvent(
                title="Varsity Basketball",
                subtitle="vs. Front Range",
                date="2026-03-10",
                time="4:00 PM",
                location="Main Gym",
                category="Basketball",
                source="athletics",
                badge="HOME",
                priority=3,
                accent="#0C3A6B",
                audiences=["upper-school"],
                team="Varsity Basketball",
                opponent="Front Range",
                is_home=True,
                metadata={"source_type": "game", "sport": "basketball"},
            ),
            PosterEvent(
                title="Spring Concert",
                subtitle="Music",
                date="2026-03-11",
                time="7:00 PM",
                location="PAC",
                category="Music",
                source="arts",
                badge="EVENT",
                priority=4,
                accent="#A11919",
                audiences=["upper-school"],
                team="Spring Concert",
                metadata={"source_type": "arts"},
            ),
        ]

        self.client.application.config["EMAILS_AUTOMATION_KEY"] = ""
        forbidden = self.client.post("/api/emails/automation/weeks/2026-03-09/scheduled-ingest")
        self.assertEqual(forbidden.status_code, 503)

        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        created = self.client.post(
            "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
            headers={"X-Automation-Key": "wrong-key"},
        )
        self.assertEqual(created.status_code, 403)

        created = self.client.post(
            "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
            headers={"X-Automation-Key": "secret-key"},
        )

        self.assertEqual(created.status_code, 200)
        created_payload = created.get_json()
        assert created_payload is not None
        self.assertEqual(created_payload["action"], "created")
        self.assertEqual(created_payload["reason"], "created_from_sources")
        self.assertEqual(created_payload["source_summary"]["athletics_events"], 1)
        self.assertEqual(created_payload["source_summary"]["arts_events"], 1)
        self.assertEqual(len(created_payload["week"]["events"]), 2)
        self.assertEqual(created_payload["week"]["metadata"]["scheduled_ingest"]["action"], "created")
        self.assertEqual(mock_fetch_week_events.call_count, 1)

        skipped = self.client.post(
            "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
            headers={"X-Automation-Key": "secret-key"},
        )

        self.assertEqual(skipped.status_code, 200)
        skipped_payload = skipped.get_json()
        assert skipped_payload is not None
        self.assertEqual(skipped_payload["action"], "skipped")
        self.assertEqual(skipped_payload["reason"], "existing_draft")
        self.assertEqual(skipped_payload["week"]["metadata"]["scheduled_ingest"]["action"], "skipped")
        self.assertEqual(mock_fetch_week_events.call_count, 1)

    @patch.object(weekly_ingest, "fetch_week_events")
    def test_source_refresh_preserves_custom_events_and_resets_review_state(self, mock_fetch_week_events):
        mock_fetch_week_events.return_value = [
            PosterEvent(
                title="Updated Varsity Basketball",
                subtitle="vs. Kent",
                date="2026-03-10",
                time="5:00 PM",
                location="Main Gym",
                category="Basketball",
                source="athletics",
                badge="AWAY",
                priority=3,
                accent="#0C3A6B",
                audiences=["upper-school"],
                team="Updated Varsity Basketball",
                opponent="Kent",
                is_home=False,
                metadata={"source_type": "game", "sport": "basketball"},
            )
        ]

        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "Original Heading",
                "notes": "Keep these notes",
                "delivery": {"mode": "postpone", "send_on": "2026-03-11"},
                "copy_overrides": {
                    "hero_text": "Hero summary",
                    "cta_text": "Come support the teams.",
                },
                "subject_overrides": {
                    "middle-school": "Middle School Athletics Update",
                    "upper-school": "Upper School Athletics Update",
                },
                "events": [
                    {
                        "id": "legacy-athletics",
                        "kind": "game",
                        "source": "athletics",
                        "title": "Old Athletics Row",
                        "team": "Old Athletics Row",
                        "opponent": "Legacy Opponent",
                        "start_date": "2026-03-10",
                        "end_date": "2026-03-10",
                        "time_text": "4:00 PM",
                        "location": "Old Gym",
                        "category": "Basketball",
                        "audiences": ["upper-school"],
                    },
                    {
                        "id": "custom-row",
                        "kind": "event",
                        "source": "custom",
                        "title": "Custom Announcement",
                        "start_date": "2026-03-12",
                        "end_date": "2026-03-12",
                        "time_text": "All Day",
                        "location": "Campus",
                        "category": "Community",
                        "audiences": ["middle-school", "upper-school"],
                        "status": "hidden",
                    },
                ],
            },
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        response = self.client.post("/api/emails/weeks/2026-03-09/source-refresh")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["action"], "refreshed")
        self.assertEqual(payload["reason"], "merged_source_events")
        self.assertEqual(payload["week"]["heading"], "Original Heading")
        self.assertEqual(payload["week"]["notes"], "Keep these notes")
        self.assertEqual(payload["week"]["delivery"]["mode"], "postpone")
        self.assertEqual(payload["week"]["delivery"]["send_on"], "2026-03-11")
        self.assertEqual(payload["week"]["copy_overrides"]["hero_text"], "Hero summary")
        self.assertEqual(payload["week"]["copy_overrides"]["cta_text"], "Come support the teams.")
        self.assertEqual(payload["week"]["subject_overrides"]["middle-school"], "Middle School Athletics Update")
        self.assertEqual(payload["week"]["subject_overrides"]["upper-school"], "Upper School Athletics Update")
        self.assertFalse(payload["week"]["approval"]["approved"])
        self.assertFalse(payload["week"]["sent"]["sent"])
        self.assertFalse(payload["week"]["sent"]["sending"])
        self.assertEqual(payload["week"]["metadata"]["manual_refresh"]["status"], "success")
        titles = [event["title"] for event in payload["week"]["events"]]
        self.assertIn("Custom Announcement", titles)
        self.assertIn("Updated Varsity Basketball", titles)
        old_row = next(event for event in payload["week"]["events"] if event["title"] == "Old Athletics Row")
        self.assertEqual(old_row["status"], "hidden")
        self.assertTrue(old_row["metadata"]["removed_from_source"])
        self.assertEqual(payload["changes"]["counts"]["removed"], 1)
        self.assertEqual(payload["changes"]["counts"]["added"], 1)

    def test_weekly_email_backend_flow(self):
        save_response = self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "This Week at Kent Denver",
                "events": [
                    {
                        "id": "ms-basketball",
                        "kind": "game",
                        "source": "athletics",
                        "title": "Middle School Boys Basketball",
                        "team": "Middle School Boys Basketball",
                        "opponent": "Denver Academy",
                        "start_date": "2026-03-10",
                        "end_date": "2026-03-10",
                        "time": "4:00 PM",
                        "location": "Main Gym",
                        "category": "Basketball",
                        "audiences": ["middle-school"],
                        "is_home": True,
                    },
                    {
                        "id": "fundraiser",
                        "kind": "event",
                        "source": "custom",
                        "title": "Food Drive",
                        "start_date": "2026-03-11",
                        "end_date": "2026-03-13",
                        "time": "All Day",
                        "location": "Campus Center",
                        "category": "Community",
                        "audiences": ["middle-school", "upper-school"],
                    },
                ],
            },
        )

        self.assertEqual(save_response.status_code, 200)
        save_payload = save_response.get_json()
        assert save_payload is not None
        self.assertEqual(save_payload["week"]["status"], "draft")
        self.assertEqual(len(save_payload["week"]["events"]), 2)

        preview_response = self.client.post("/api/emails/weeks/2026-03-09/preview")
        self.assertEqual(preview_response.status_code, 200)
        preview_payload = preview_response.get_json()
        assert preview_payload is not None
        self.assertIn("Food Drive", preview_payload["outputs"]["middle-school"]["html"])
        self.assertIn("Food Drive", preview_payload["outputs"]["upper-school"]["html"])
        self.assertIn("Middle School Boys Basketball", preview_payload["outputs"]["middle-school"]["html"])
        self.assertNotIn("Middle School Boys Basketball", preview_payload["outputs"]["upper-school"]["html"])

        blocked_response = self.client.get("/api/emails/weeks/2026-03-09/sender-output")
        self.assertEqual(blocked_response.status_code, 200)
        blocked_payload = blocked_response.get_json()
        assert blocked_payload is not None
        self.assertFalse(blocked_payload["approved"])
        self.assertEqual(blocked_payload["delivery"]["mode"], "default")
        self.assertEqual(blocked_payload["outputs"], {})
        self.assertEqual(set(blocked_payload["audience_event_counts"]), {"middle-school", "upper-school"})

        approve_response = self.client.post(
            "/api/emails/weeks/2026-03-09/approve",
            headers={"X-Email-Actor": "tester"},
        )
        self.assertEqual(approve_response.status_code, 200)
        approve_payload = approve_response.get_json()
        assert approve_payload is not None
        self.assertTrue(approve_payload["week"]["approval"]["approved"])
        self.assertEqual(approve_payload["week"]["approval"]["approved_by"], "tester")

        sender_response = self.client.get("/api/emails/weeks/2026-03-09/sender-output?audience=middle-school")
        self.assertEqual(sender_response.status_code, 200)
        sender_payload = sender_response.get_json()
        assert sender_payload is not None
        self.assertEqual(sender_payload["output"]["audience"], "middle-school")
        self.assertIn("Sports", sender_payload["output"]["subject"])
        self.assertIn("Food Drive", sender_payload["output"]["html"])
        self.assertFalse(sender_payload["sent"]["sent"])
        self.assertFalse(sender_payload["sent"]["sending"])

        claim_response = self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sending"},
            headers={"X-Email-Actor": "sender-bot"},
        )
        self.assertEqual(claim_response.status_code, 200)
        claim_payload = claim_response.get_json()
        assert claim_payload is not None
        self.assertTrue(claim_payload["sent"]["sending"])
        self.assertEqual(claim_payload["sent"]["sending_by"], "sender-bot")

        duplicate_claim = self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sending"},
            headers={"X-Email-Actor": "sender-bot"},
        )
        self.assertEqual(duplicate_claim.status_code, 409)

        sender_during_claim = self.client.get("/api/emails/weeks/2026-03-09/sender-output?audience=upper-school")
        self.assertEqual(sender_during_claim.status_code, 200)
        sender_during_payload = sender_during_claim.get_json()
        assert sender_during_payload is not None
        self.assertTrue(sender_during_payload["sent"]["sending"])

        sent_response = self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sent"},
            headers={"X-Email-Actor": "sender-bot"},
        )
        self.assertEqual(sent_response.status_code, 200)
        sent_payload = sent_response.get_json()
        assert sent_payload is not None
        self.assertTrue(sent_payload["sent"]["sent"])
        self.assertEqual(sent_payload["sent"]["sent_by"], "sender-bot")
        self.assertFalse(sent_payload["sent"]["sending"])

        sender_after_sent = self.client.get("/api/emails/weeks/2026-03-09/sender-output?audience=upper-school")
        self.assertEqual(sender_after_sent.status_code, 200)
        sender_after_payload = sender_after_sent.get_json()
        assert sender_after_payload is not None
        self.assertTrue(sender_after_payload["sent"]["sent"])

    def test_preview_and_sender_output_include_subject_overrides_notes_and_links(self):
        save_response = self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "Championship Week",
                "notes": "Families can use the links below for details and campus logistics.",
                "subject_overrides": {
                    "middle-school": "Middle School Weekly Highlights",
                    "upper-school": "Upper School Weekly Highlights",
                },
                "events": [
                    {
                        "id": "community-night",
                        "kind": "event",
                        "source": "custom",
                        "title": "Community Night",
                        "start_date": "2026-03-11",
                        "end_date": "2026-03-11",
                        "time_text": "6:30 PM",
                        "location": "Campus Center",
                        "category": "Community",
                        "audiences": ["middle-school", "upper-school"],
                        "description": "Bring a canned good for the service drive.",
                        "link": "https://www.kentdenver.org/community-night",
                        "icon": "calendar-days",
                    }
                ],
            },
        )

        self.assertEqual(save_response.status_code, 200)

        preview_response = self.client.post("/api/emails/weeks/2026-03-09/preview")

        self.assertEqual(preview_response.status_code, 200)
        preview_payload = preview_response.get_json()
        assert preview_payload is not None
        middle_output = preview_payload["outputs"]["middle-school"]
        self.assertEqual(middle_output["subject"], "Middle School Weekly Highlights")
        # The middle-school email holds only a staff "Community Night", which is neither a game nor a performance.
        self.assertEqual(middle_output["default_subject"], "This Week at Kent Denver: March 9 - 15")
        self.assertIn("Championship Week", middle_output["html"])
        self.assertIn("Families can use the links below for details and campus logistics.", middle_output["html"])
        self.assertIn("Bring a canned good for the service drive.", middle_output["html"])
        self.assertIn("https://www.kentdenver.org/community-night", middle_output["html"])
        # SVG icons do not render in Gmail or Outlook, so the email no longer links them.
        self.assertNotIn("/static/icons/", middle_output["html"])

        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "tester"})
        sender_response = self.client.get("/api/emails/weeks/2026-03-09/sender-output?audience=upper-school")

        self.assertEqual(sender_response.status_code, 200)
        sender_payload = sender_response.get_json()
        assert sender_payload is not None
        self.assertEqual(sender_payload["output"]["subject"], "Upper School Weekly Highlights")
        self.assertNotIn("/static/icons/", sender_payload["output"]["html"])

    def test_save_week_normalizes_non_monday_request_to_week_monday(self):
        response = self.client.put(
            "/api/emails/weeks/2026-03-11",
            json={
                "start_date": "2026-03-11",
                "end_date": "2026-03-15",
                "events": [],
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["week"]["week_id"], "2026-03-09")
        self.assertEqual(payload["week"]["start_date"], "2026-03-09")

    def test_skip_delivery_blocks_approval_and_sender_output_reflects_skip(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "delivery": {"mode": "skip"},
                "events": [],
            },
        )

        approve = self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        self.assertEqual(approve.status_code, 409)
        approve_payload = approve.get_json()
        assert approve_payload is not None
        self.assertIn("no email this week", approve_payload["error"].lower())

        sender_output = self.client.get("/api/emails/weeks/2026-03-09/sender-output")
        self.assertEqual(sender_output.status_code, 200)
        sender_payload = sender_output.get_json()
        assert sender_payload is not None
        self.assertFalse(sender_payload["approved"])
        self.assertEqual(sender_payload["delivery"]["mode"], "skip")

    def test_clear_week_resets_events_copy_subjects_and_delivery(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "Loaded Week",
                "notes": "Clear me",
                "subject_overrides": {"middle-school": "Keep?", "upper-school": "Nope"},
                "delivery": {"mode": "postpone", "send_on": "2026-03-11"},
                "copy_overrides": {"hero_text": "Generated copy", "cta_text": "Bring someone"},
                "events": [
                    {
                        "id": "custom-row",
                        "source": "custom",
                        "kind": "event",
                        "title": "Custom Row",
                        "start_date": "2026-03-11",
                        "end_date": "2026-03-11",
                        "time_text": "All Day",
                        "location": "Campus",
                        "category": "Community",
                        "audiences": ["middle-school", "upper-school"],
                    }
                ],
            },
        )

        clear = self.client.post("/api/emails/weeks/2026-03-09/clear", headers={"X-Email-Actor": "admin-ui"})
        self.assertEqual(clear.status_code, 200)
        payload = clear.get_json()
        assert payload is not None
        self.assertEqual(payload["week"]["heading"], "This Week at Kent Denver")
        self.assertEqual(payload["week"]["notes"], "")
        self.assertEqual(payload["week"]["subject_overrides"], {})
        self.assertEqual(payload["week"]["copy_overrides"]["hero_text"], "")
        self.assertEqual(payload["week"]["copy_overrides"]["cta_text"], "")
        self.assertEqual(payload["week"]["delivery"]["mode"], "default")
        self.assertEqual(payload["week"]["delivery"]["send_on"], "2026-03-08")
        self.assertEqual(payload["week"]["events"], [])

    def test_save_create_clear_and_approve_routes_cover_runtime_and_missing_paths(self):
        store = self.client.application.config["EMAILS_STORE"]

        with patch.object(store, "save_week", side_effect=RuntimeError("save unavailable")):
            save_failed = self.client.put(
                "/api/emails/weeks/2026-03-09",
                json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
            )
        self.assertEqual(save_failed.status_code, 503)

        with patch.object(store, "add_event", side_effect=ValueError("Week is locked for sending. Mark it unsent before editing the draft.")):
            add_failed = self.client.post(
                "/api/emails/weeks/2026-03-09/events",
                json={"title": "Community Night", "start_date": "2026-03-11", "end_date": "2026-03-11"},
            )
        self.assertEqual(add_failed.status_code, 409)

        missing_clear = self.client.post("/api/emails/weeks/2026-03-09/clear")
        self.assertEqual(missing_clear.status_code, 404)

        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        with patch.object(store, "save_week", side_effect=RuntimeError("clear unavailable")):
            clear_failed = self.client.post("/api/emails/weeks/2026-03-09/clear")
        self.assertEqual(clear_failed.status_code, 503)

        with patch.object(store, "approve_week", side_effect=KeyError("2026-03-09")):
            approve_missing = self.client.post("/api/emails/weeks/2026-03-09/approve")
        self.assertEqual(approve_missing.status_code, 404)

        with patch.object(store, "approve_week", side_effect=RuntimeError("approval unavailable")):
            approve_failed = self.client.post("/api/emails/weeks/2026-03-09/approve")
        self.assertEqual(approve_failed.status_code, 503)

    @patch("sl_emails.web.routes.emails_api.generate_week_copy")
    def test_ai_copy_endpoint_updates_editable_copy_fields(self, mock_generate_week_copy):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        mock_generate_week_copy.return_value = {
            "heading": "AI Week",
            "notes": "AI note",
            "subject_overrides": {"middle-school": "AI MS", "upper-school": "AI US"},
            "copy_overrides": {
                "hero_text": "Hero",
                "intro_title": "Intro",
                "intro_text": "Summary",
                "spotlight_label": "Spotlight",
                "schedule_label": "Schedule",
                "also_on_schedule_label": "Also on schedule",
                "empty_day_template": "Nothing on {weekday}.",
                "cta_eyebrow": "Join Us",
                "cta_title": "See You There",
                "cta_text": "Bring a friend.",
            },
            "copy_overrides_by_audience": {
                "middle-school": {
                    "hero_text": "MS hero",
                    "intro_title": "MS intro",
                    "intro_text": "MS summary",
                    "spotlight_label": "Spotlight",
                    "schedule_label": "Schedule",
                    "also_on_schedule_label": "Also on schedule",
                    "empty_day_template": "Nothing on {weekday}.",
                    "cta_eyebrow": "Join Us",
                    "cta_title": "See You There",
                    "cta_text": "MS cta.",
                },
                "upper-school": {
                    "hero_text": "US hero",
                    "intro_title": "US intro",
                    "intro_text": "US summary",
                    "spotlight_label": "Spotlight",
                    "schedule_label": "Schedule",
                    "also_on_schedule_label": "Also on schedule",
                    "empty_day_template": "Nothing on {weekday}.",
                    "cta_eyebrow": "Join Us",
                    "cta_title": "See You There",
                    "cta_text": "US cta.",
                },
            },
        }

        response = self.client.post("/api/emails/weeks/2026-03-09/ai-copy", headers={"X-Email-Actor": "admin-ui"})

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["week"]["heading"], "AI Week")
        self.assertEqual(payload["week"]["notes"], "AI note")
        self.assertEqual(payload["week"]["subject_overrides"]["middle-school"], "AI MS")
        self.assertEqual(payload["week"]["copy_overrides"]["hero_text"], "Hero")
        self.assertEqual(payload["week"]["copy_overrides"]["cta_text"], "Bring a friend.")
        self.assertEqual(payload["week"]["copy_overrides_by_audience"]["middle-school"]["intro_text"], "MS summary")
        self.assertEqual(payload["week"]["copy_overrides_by_audience"]["upper-school"]["intro_text"], "US summary")

    def test_request_review_fallback_and_runtime_paths(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "events": [
                    {
                        "id": "existing-event",
                        "source": "custom",
                        "kind": "event",
                        "title": "Keep Me",
                        "start_date": "2026-03-11",
                        "end_date": "2026-03-11",
                        "time_text": "All Day",
                        "location": "Campus",
                        "category": "Community",
                        "audiences": ["middle-school", "upper-school"],
                    }
                ],
            },
        )
        emails_store = self.client.application.config["EMAILS_STORE"]

        failing_store = _FailingReviewRequestStore()
        created = failing_store.submit_request(
            {
                "title": "Community Night",
                "start_date": "2026-03-11",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            }
        )
        self.client.application.config["EMAILS_REQUEST_STORE"] = failing_store
        rollback_response = self.client.post(f"/api/emails/weeks/{created.week_id}/requests/{created.request_id}/approve")
        self.assertEqual(rollback_response.status_code, 503)
        week_after_rollback = emails_store.get_week("2026-03-09")
        assert week_after_rollback is not None
        self.assertEqual([event.title for event in week_after_rollback.events], ["Keep Me"])

        legacy_store = _LegacyRequestStore()
        legacy_request = legacy_store.submit_request(
            {
                "title": "Legacy Approval",
                "start_date": "2026-03-12",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            }
        )
        self.client.application.config["EMAILS_REQUEST_STORE"] = legacy_store
        legacy_response = self.client.post(
            f"/api/emails/weeks/{legacy_request.week_id}/requests/{legacy_request.request_id}/approve",
            json={"reviewer_notes": "Looks good"},
        )
        self.assertEqual(legacy_response.status_code, 200)
        legacy_payload = legacy_response.get_json()
        assert legacy_payload is not None
        self.assertEqual(legacy_payload["request"]["review"]["resolved_event_id"], f"request-{legacy_request.request_id}")

        deny_store = _FailingReviewRequestStore()
        deny_request = deny_store.submit_request(
            {
                "title": "Denied Later",
                "start_date": "2026-03-13",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            }
        )
        self.client.application.config["EMAILS_REQUEST_STORE"] = deny_store
        deny_failed = self.client.post(f"/api/emails/weeks/{deny_request.week_id}/requests/{deny_request.request_id}/deny")
        self.assertEqual(deny_failed.status_code, 503)

        self.client.application.config["EMAILS_REQUEST_STORE"] = MemoryEventRequestStore()

    def test_ai_copy_endpoint_returns_503_when_gemini_is_unconfigured(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )

        response = self.client.post("/api/emails/weeks/2026-03-09/ai-copy", headers={"X-Email-Actor": "admin-ui"})

        self.assertEqual(response.status_code, 503)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("gemini api key", payload["error"].lower())

    def test_ai_copy_sender_output_send_and_automation_success_paths_cover_remaining_errors(self):
        missing_ai = self.client.post("/api/emails/weeks/2026-03-09/ai-copy")
        self.assertEqual(missing_ai.status_code, 404)

        missing_sender = self.client.get("/api/emails/weeks/2026-03-09/sender-output")
        self.assertEqual(missing_sender.status_code, 404)

        missing_sent = self.client.post("/api/emails/weeks/2026-03-09/sent")
        self.assertEqual(missing_sent.status_code, 404)

        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        store = self.client.application.config["EMAILS_STORE"]

        invalid_state = self.client.post("/api/emails/weeks/2026-03-09/sent", json={"state": "bad-state"})
        self.assertEqual(invalid_state.status_code, 400)

        with patch("sl_emails.web.routes.emails_api.generate_week_copy", return_value={"heading": "", "notes": "", "subject_overrides": {}, "copy_overrides": {}}):
            with patch.object(store, "save_week", side_effect=RuntimeError("save unavailable")):
                ai_save_failed = self.client.post("/api/emails/weeks/2026-03-09/ai-copy")
        self.assertEqual(ai_save_failed.status_code, 503)

        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})

        with patch("sl_emails.web.routes.emails_api.build_weekly_email_outputs", side_effect=RuntimeError("render unavailable")):
            sender_failed = self.client.get("/api/emails/weeks/2026-03-09/sender-output?audience=middle-school")
        self.assertEqual(sender_failed.status_code, 503)

        with patch.object(store, "mark_week_sent", side_effect=RuntimeError("send unavailable")):
            sent_failed = self.client.post("/api/emails/weeks/2026-03-09/sent")
        self.assertEqual(sent_failed.status_code, 503)

        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        activity_response = self.client.post(
            "/api/emails/automation/weeks/2026-03-09/activity",
            headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
            json={
                "event_type": "gmail_send",
                "status": "success",
                "message": "Sent weekly email",
                "details": {"occurred_at": "2026-03-09T16:00:00Z", "sent_count": 2},
            },
        )
        self.assertEqual(activity_response.status_code, 200)
        week = store.get_week("2026-03-09")
        assert week is not None
        self.assertEqual(week.metadata["gmail_send"]["sent_count"], 2)

    def test_source_refresh_and_scheduled_ingest_cover_value_and_runtime_errors(self):
        with patch("sl_emails.web.routes.emails_api.source_refresh_week", side_effect=ValueError("bad refresh state")):
            refresh_value_error = self.client.post("/api/emails/weeks/2026-03-09/source-refresh")
        self.assertEqual(refresh_value_error.status_code, 400)

        with patch("sl_emails.web.routes.emails_api.source_refresh_week", side_effect=RuntimeError("refresh unavailable")):
            refresh_runtime_error = self.client.post("/api/emails/weeks/2026-03-09/source-refresh")
        self.assertEqual(refresh_runtime_error.status_code, 503)

        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        with patch("sl_emails.web.routes.emails_api.scheduled_ingest_week", side_effect=ValueError("bad ingest state")):
            ingest_value_error = self.client.post(
                "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
                headers={"X-Automation-Key": "secret-key"},
            )
        self.assertEqual(ingest_value_error.status_code, 400)

        with patch("sl_emails.web.routes.emails_api.scheduled_ingest_week", side_effect=RuntimeError("ingest unavailable")):
            ingest_runtime_error = self.client.post(
                "/api/emails/automation/weeks/2026-03-09/scheduled-ingest",
                headers={"X-Automation-Key": "secret-key"},
            )
        self.assertEqual(ingest_runtime_error.status_code, 503)

    def test_preview_uses_copy_override_text_when_present(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "copy_overrides": {
                    "hero_text": "Custom hero line",
                    "intro_title": "Custom intro",
                    "intro_text": "Personalized weekly summary.",
                    "cta_eyebrow": "Show Up",
                    "cta_title": "Make Some Noise",
                    "cta_text": "Bring the blue and white.",
                },
                "events": [],
            },
        )

        response = self.client.post("/api/emails/weeks/2026-03-09/preview")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        html = payload["outputs"]["middle-school"]["html"]
        self.assertIn("Custom hero line", html)
        self.assertIn("Custom intro", html)
        self.assertIn("Personalized weekly summary.", html)
        self.assertIn("Show Up", html)
        self.assertIn("Make Some Noise", html)
        self.assertIn("Bring the blue and white.", html)

    def test_weekly_save_infers_middle_school_audience_for_source_imports(self):
        save_response = self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "This Week at Kent Denver",
                "events": [
                    {
                        "id": "ms-soccer",
                        "kind": "game",
                        "source": "athletics",
                        "title": "Middle School Girls Soccer",
                        "team": "Middle School Girls Soccer",
                        "subtitle": "vs. Front Range",
                        "opponent": "Front Range",
                        "start_date": "2026-03-10",
                        "end_date": "2026-03-10",
                        "time_text": "4:00 PM",
                        "location": "North Field",
                        "category": "Soccer",
                        "is_home": True,
                        "metadata": {"source_type": "game"},
                    }
                ],
            },
        )

        self.assertEqual(save_response.status_code, 200)
        save_payload = save_response.get_json()
        assert save_payload is not None
        event = save_payload["week"]["events"][0]
        self.assertEqual(event["audiences"], ["middle-school"])

        preview_response = self.client.post("/api/emails/weeks/2026-03-09/preview")

        self.assertEqual(preview_response.status_code, 200)
        preview_payload = preview_response.get_json()
        assert preview_payload is not None
        self.assertIn("Middle School Girls Soccer", preview_payload["outputs"]["middle-school"]["html"])
        self.assertNotIn("Middle School Girls Soccer", preview_payload["outputs"]["upper-school"]["html"])

    def test_claim_send_requires_approval(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )

        response = self.client.post("/api/emails/weeks/2026-03-09/sent", json={"state": "sending"})

        self.assertEqual(response.status_code, 409)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("approved", payload["error"].lower())

    def test_mark_sent_requires_approval(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )

        response = self.client.post("/api/emails/weeks/2026-03-09/sent")

        self.assertEqual(response.status_code, 409)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("approved", payload["error"].lower())

    def test_mark_sent_requires_send_claim(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})

        response = self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sent"},
            headers={"X-Email-Actor": "sender-bot"},
        )

        self.assertEqual(response.status_code, 409)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("claimed for sending", payload["error"].lower())

    def test_mark_unsent_clears_sent_state_and_preserves_approval(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sent"},
            headers={"X-Email-Actor": "sender-bot"},
        )

        response = self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "unsent"},
            headers={"X-Email-Actor": "admin-ui"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertFalse(payload["sent"]["sent"])
        self.assertFalse(payload["sent"]["sending"])
        self.assertEqual(payload["sent"]["sent_by"], "")
        self.assertEqual(payload["sent"]["sending_by"], "")
        self.assertTrue(payload["week"]["approval"]["approved"])

    def test_automation_key_can_fetch_sender_output_and_update_sent_state(self):
        self.client.application.config["EMAILS_AUTOMATION_KEY"] = "secret-key"
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        self.logout()

        sender_response = self.client.get(
            "/api/emails/weeks/2026-03-09/sender-output",
            headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
        )
        self.assertEqual(sender_response.status_code, 200)

        claim_response = self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sending"},
            headers={"X-Automation-Key": "secret-key", "X-Email-Actor": "google-apps-script"},
        )
        self.assertEqual(claim_response.status_code, 200)
        claim_payload = claim_response.get_json()
        assert claim_payload is not None
        self.assertTrue(claim_payload["sent"]["sending"])

    def test_manual_send_requires_approved_unsent_week_and_settings(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )

        unapproved = self.client.post("/api/emails/weeks/2026-03-09/manual-send")
        self.assertEqual(unapproved.status_code, 409)
        self.assertIn("approved", unapproved.get_json()["error"].lower())

        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        missing_config = self.client.post("/api/emails/weeks/2026-03-09/manual-send")
        self.assertEqual(missing_config.status_code, 503)
        self.assertIn("/emails/settings", missing_config.get_json()["error"])

        settings_store = self.client.application.config["EMAILS_SETTINGS_STORE"]
        settings_store.update_settings(
            automation_metadata={
                "automation_key": "secret-key",
                "apps_script_web_app_url": "https://script.google.com/macros/s/deployment/exec",
            },
            actor="admin-user",
        )
        self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sending"},
            headers={"X-Email-Actor": "sender-bot"},
        )

        locked = self.client.post("/api/emails/weeks/2026-03-09/manual-send")
        self.assertEqual(locked.status_code, 409)
        self.assertIn("claimed", locked.get_json()["error"].lower())

    @patch("sl_emails.web.routes.emails_api.requests.post")
    def test_manual_send_posts_to_apps_script_and_returns_refreshed_week(self, mock_post):
        store = self.client.application.config["EMAILS_STORE"]
        settings_store = self.client.application.config["EMAILS_SETTINGS_STORE"]
        settings_store.update_settings(
            automation_metadata={
                "automation_key": "secret-key",
                "apps_script_web_app_url": "https://script.google.com/macros/s/deployment/exec",
            },
            actor="admin-user",
        )
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})

        def _send(url, json, timeout, allow_redirects):
            self.assertEqual(url, "https://script.google.com/macros/s/deployment/exec")
            self.assertEqual(json["action"], "send_sports_email")
            self.assertEqual(json["week_id"], "2026-03-09")
            self.assertEqual(json["automation_key"], "secret-key")
            self.assertEqual(json["actor"], "admin-ui")
            self.assertEqual(timeout, 60)
            self.assertTrue(allow_redirects)
            store.claim_week_send("2026-03-09", sending_by="google-apps-script")
            sent = store.mark_week_sent("2026-03-09", sent_by="google-apps-script")
            return _FakeManualSendResponse(payload={"ok": True, "status": "sent", "sent": sent.sent})

        mock_post.side_effect = _send

        response = self.client.post(
            "/api/emails/weeks/2026-03-09/manual-send",
            headers={"X-Email-Actor": "admin-ui"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertTrue(payload["week"]["sent"]["sent"])
        self.assertEqual(payload["week"]["sent"]["sent_by"], "google-apps-script")
        self.assertEqual(mock_post.call_count, 1)

    @patch("sl_emails.web.routes.emails_api.requests.post")
    def test_manual_send_maps_apps_script_failure_to_bad_gateway(self, mock_post):
        settings_store = self.client.application.config["EMAILS_SETTINGS_STORE"]
        settings_store.update_settings(
            automation_metadata={
                "automation_key": "secret-key",
                "apps_script_web_app_url": "https://script.google.com/macros/s/deployment/exec",
            },
            actor="admin-user",
        )
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        mock_post.return_value = _FakeManualSendResponse(payload={"ok": False, "error": "script failed"})

        response = self.client.post("/api/emails/weeks/2026-03-09/manual-send")

        self.assertEqual(response.status_code, 502)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["error"], "script failed")

    @patch("sl_emails.web.routes.emails_settings.requests.post")
    def test_settings_app_script_connection_test_posts_ping_only(self, mock_post):
        mock_post.return_value = _FakeManualSendResponse(payload={"ok": True, "status": "pong", "service": "sports-email-sender"})

        response = self.client.post(
            "/api/emails/settings/test-apps-script",
            json={
                "automation_metadata": {
                    "automation_key": "secret-key",
                    "apps_script_web_app_url": "https://script.google.com/macros/s/deployment/exec",
                }
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["apps_script"]["status"], "pong")
        mock_post.assert_called_once()
        _, kwargs = mock_post.call_args
        self.assertEqual(kwargs["json"]["action"], "ping")
        self.assertEqual(kwargs["json"]["automation_key"], "secret-key")
        self.assertNotIn("week_id", kwargs["json"])
        self.assertEqual(kwargs["timeout"], 20)

    @patch("sl_emails.web.routes.emails_settings.requests.post")
    def test_settings_app_script_connection_test_maps_failures(self, mock_post):
        missing = self.client.post(
            "/api/emails/settings/test-apps-script",
            json={"automation_metadata": {"automation_key": "", "apps_script_web_app_url": ""}},
        )
        self.assertEqual(missing.status_code, 400)

        mock_post.return_value = _FakeManualSendResponse(payload={"ok": False, "error": "bad key"})
        failed = self.client.post(
            "/api/emails/settings/test-apps-script",
            json={
                "automation_metadata": {
                    "automation_key": "secret-key",
                    "apps_script_web_app_url": "https://script.google.com/macros/s/deployment/exec",
                }
            },
        )
        self.assertEqual(failed.status_code, 502)
        self.assertEqual(failed.get_json()["error"], "bad key")

    def test_mark_unsent_clears_sending_lock_and_save_still_resets_approval(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "Original Heading",
                "events": [],
            },
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sending"},
            headers={"X-Email-Actor": "sender-bot"},
        )

        reset_response = self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "unsent"},
            headers={"X-Email-Actor": "admin-ui"},
        )

        self.assertEqual(reset_response.status_code, 200)
        reset_payload = reset_response.get_json()
        assert reset_payload is not None
        self.assertFalse(reset_payload["sent"]["sent"])
        self.assertFalse(reset_payload["sent"]["sending"])
        self.assertTrue(reset_payload["week"]["approval"]["approved"])

        save_response = self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "Updated Heading",
                "events": [],
            },
        )

        self.assertEqual(save_response.status_code, 200)
        save_payload = save_response.get_json()
        assert save_payload is not None
        self.assertFalse(save_payload["week"]["approval"]["approved"])
        self.assertFalse(save_payload["week"]["sent"]["sent"])
        self.assertFalse(save_payload["week"]["sent"]["sending"])

    def test_save_week_rejects_send_locked_week(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve", headers={"X-Email-Actor": "reviewer"})
        self.client.post(
            "/api/emails/weeks/2026-03-09/sent",
            json={"state": "sending"},
            headers={"X-Email-Actor": "sender-bot"},
        )

        response = self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "heading": "Edited", "events": []},
        )

        self.assertEqual(response.status_code, 409)
        payload = response.get_json()
        assert payload is not None
        self.assertIn("mark it unsent", payload["error"].lower())

    def test_create_custom_event_resets_approval(self):
        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve")

        event_response = self.client.post(
            "/api/emails/weeks/2026-03-09/events",
            json={
                "title": "Admissions Night",
                "start_date": "2026-03-12",
                "end_date": "2026-03-12",
                "time": "6:00 PM",
                "location": "Welcome Center",
                "category": "Admissions",
            },
        )

        self.assertEqual(event_response.status_code, 201)
        payload = event_response.get_json()
        assert payload is not None
        self.assertFalse(payload["week"]["approval"]["approved"])
        self.assertEqual(payload["event"]["source"], "custom")

    def test_approving_event_request_adds_custom_event_and_resets_approval(self):
        request_response = self.client.post(
            "/api/emails/requests",
            json={
                "title": "Admissions Night",
                "start_date": "2026-03-12",
                "end_date": "2026-03-12",
                "time_text": "6:00 PM",
                "location": "Welcome Center",
                "category": "Admissions",
                "description": "Meet the coaches and tour the campus.",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            },
        )
        request_payload = request_response.get_json()
        assert request_payload is not None
        request_id = request_payload["request"]["request_id"]

        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={"start_date": "2026-03-09", "end_date": "2026-03-15", "events": []},
        )
        self.client.post("/api/emails/weeks/2026-03-09/approve")

        response = self.client.post(
            f"/api/emails/weeks/2026-03-09/requests/{request_id}/approve",
            json={"reviewer_notes": "Looks good for this week."},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["request"]["status"], "approved")
        self.assertEqual(payload["request"]["review"]["decision"], "approved")
        self.assertEqual(payload["request"]["review"]["resolved_event_id"], f"request-{request_id}")
        self.assertFalse(payload["week"]["approval"]["approved"])
        self.assertEqual(payload["week"]["events"][0]["source"], "custom")
        self.assertEqual(payload["week"]["events"][0]["metadata"]["request_id"], request_id)

    def test_approving_event_request_rolls_back_week_if_review_write_fails(self):
        self.client.application.config["EMAILS_REQUEST_STORE"] = _FailingReviewRequestStore()
        failing_store = self.client.application.config["EMAILS_REQUEST_STORE"]
        request_record = failing_store.submit_request(
            {
                "title": "Admissions Night",
                "start_date": "2026-03-12",
                "end_date": "2026-03-12",
                "time_text": "6:00 PM",
                "location": "Welcome Center",
                "category": "Admissions",
                "requester_name": "Jordan Smith",
                "requester_email": "jordan@kentdenver.org",
            }
        )

        self.client.put(
            "/api/emails/weeks/2026-03-09",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-15",
                "heading": "Original Heading",
                "events": [],
            },
        )

        response = self.client.post(
            f"/api/emails/weeks/2026-03-09/requests/{request_record.request_id}/approve",
            json={"reviewer_notes": "Looks good for this week."},
        )

        self.assertEqual(response.status_code, 503)
        week_response = self.client.get("/api/emails/weeks/2026-03-09")
        self.assertEqual(week_response.status_code, 200)
        week_payload = week_response.get_json()
        assert week_payload is not None
        self.assertEqual(week_payload["week"]["events"], [])

    def test_denying_event_request_records_review_without_creating_event(self):
        request_response = self.client.post(
            "/api/emails/requests",
            json={
                "title": "Film Club Note",
                "start_date": "2026-03-10",
                "end_date": "2026-03-10",
                "time_text": "3:30 PM",
                "location": "Screening Room",
                "category": "Club",
                "requester_name": "Morgan Lee",
                "requester_email": "morgan@kentdenver.org",
            },
        )
        request_payload = request_response.get_json()
        assert request_payload is not None
        request_id = request_payload["request"]["request_id"]

        response = self.client.post(
            f"/api/emails/weeks/2026-03-09/requests/{request_id}/deny",
            json={"reviewer_notes": "This is outside the sports email scope."},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        assert payload is not None
        self.assertEqual(payload["request"]["status"], "denied")
        self.assertEqual(payload["request"]["review"]["decision"], "denied")

        week_response = self.client.get("/api/emails/weeks/2026-03-09")
        self.assertEqual(week_response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
