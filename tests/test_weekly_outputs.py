import unittest

from sl_emails.domain.weekly import WeeklyDraftRecord, WeeklyEventRecord, default_copy_overrides, default_delivery_state, infer_audiences
from sl_emails.services.weekly_outputs import (
    build_weekly_email_outputs,
    default_subject_for_date_range,
    extract_subject,
    renderable_events_for_audience,
)


class _FakeGenerateGamesModule:
    class Game:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            self.event_type = "game"

    class Event:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            self.event_type = "arts" if kwargs.get("category") == "Music" else "event"

    @staticmethod
    def is_performance(item):
        return getattr(item, "event_type", "") == "arts"

    @staticmethod
    def format_date_range(start_date, end_date):
        return f"{start_date} - {end_date}"

    @staticmethod
    def group_games_by_date(items):
        grouped = {}
        for item in items:
            grouped.setdefault(item.date, []).append(item)
        return grouped

    @staticmethod
    def generate_html_email(grouped, date_range, sports_list, start_date, end_date, school_level, **kwargs):
        rendered_titles = []
        for items in grouped.values():
            rendered_titles.extend(getattr(item, "team", "") or getattr(item, "title", "") for item in items)
        title = kwargs.get("email_subject") or "Untitled"
        has_arts = "true" if "Music" in sports_list else "false"
        return (
            f'<html><head><meta name="has-arts-events" content="{has_arts}"><title>{title} ({date_range})</title></head>'
            f"<body>{school_level}|{sports_list}|{'|'.join(rendered_titles)}|{kwargs.get('copy_overrides', {}).get('intro_text', '')}|{kwargs.get('icon_base_url', '')}</body></html>"
        )


class WeeklyOutputsTests(unittest.TestCase):
    def _sample_week(self):
        return WeeklyDraftRecord(
            week_id="2026-03-09",
            start_date="2026-03-09",
            end_date="2026-03-15",
            heading="Championship Week",
            notes="Bring the whole family.",
            subject_overrides={"middle-school": "Middle School Highlights"},
            delivery=default_delivery_state("2026-03-09"),
            copy_overrides=default_copy_overrides(),
            events=[
                WeeklyEventRecord(
                    id="multi-day-event",
                    title="Arts Festival",
                    start_date="2026-03-10",
                    end_date="2026-03-12",
                    time_text="6:00 PM",
                    location="PAC",
                    category="Music",
                    source="arts",
                    audiences=["middle-school", "upper-school"],
                    kind="event",
                    team="Arts Festival",
                ),
                WeeklyEventRecord(
                    id="game-1",
                    title="Varsity Soccer",
                    start_date="2026-03-11",
                    end_date="2026-03-11",
                    time_text="4:00 PM",
                    location="Main Field",
                    category="Soccer",
                    source="athletics",
                    audiences=["upper-school"],
                    kind="game",
                    team="Varsity Soccer",
                    opponent="Front Range",
                    is_home=True,
                ),
                WeeklyEventRecord(
                    id="hidden-event",
                    title="Hidden Internal Note",
                    start_date="2026-03-11",
                    end_date="2026-03-11",
                    time_text="TBA",
                    location="Campus",
                    category="Community",
                    source="custom",
                    audiences=["middle-school", "upper-school"],
                    kind="event",
                    status="hidden",
                    team="Hidden Internal Note",
                ),
            ],
        )

    def test_renderable_events_for_audience_filters_hidden_and_expands_multi_day_events(self):
        week = self._sample_week()

        middle_school = renderable_events_for_audience(
            week,
            "middle-school",
            generate_games_module=_FakeGenerateGamesModule,
        )
        upper_school = renderable_events_for_audience(
            week,
            "upper-school",
            generate_games_module=_FakeGenerateGamesModule,
        )

        self.assertEqual(len(middle_school), 3)
        self.assertEqual(len(upper_school), 4)
        self.assertTrue(all("Hidden Internal Note" not in getattr(item, "title", "") for item in middle_school))
        self.assertEqual([item.date for item in middle_school], ["Mar 10 2026", "Mar 11 2026", "Mar 12 2026"])

    def test_evening_and_weekend_shows_go_to_both_audiences(self):
        both = ["middle-school", "upper-school"]

        def arts(title, date="2026-11-05", time="6:30 PM"):
            return infer_audiences({"title": title, "date": date, "time": time}, source="arts")

        self.assertEqual(arts("The Curious Incident of the Dog in the Night-Time"), both)
        self.assertEqual(arts("The Curious Incident of the Dog in the Night-Time", date="2026-11-07", time="2:00 PM"), both)
        # School-day shows and calendar notices stay with Upper School.
        self.assertEqual(arts("5 Minute Max", date="2026-11-12", time="3:30 PM"), ["upper-school"])
        self.assertEqual(arts("Homecoming Outdoor Concerts", date="2026-09-24", time="11:00 AM"), ["upper-school"])
        self.assertEqual(arts("Faculty Art Show Opens", date="2026-08-19", time="All Day"), ["upper-school"])
        self.assertEqual(arts("The ABCs of Arts in College Webinar", date="2026-04-28", time="6:30 PM"), ["upper-school"])
        # A title naming a division keeps the show with it.
        self.assertEqual(arts("Elf Jr.", date="2026-12-10"), ["middle-school"])
        self.assertEqual(arts("Annie Jr. Performance", date="2026-05-20"), ["middle-school"])
        self.assertEqual(arts("Middle School Music Concert", date="2026-11-17"), ["middle-school"])
        self.assertEqual(arts("Upper School Music Showcase", date="2026-12-03"), ["upper-school"])
        # Games still split by team name; staff events still go to both.
        self.assertEqual(infer_audiences({"team": "Field Hockey - Varsity"}, source="athletics"), ["upper-school"])
        self.assertEqual(infer_audiences({"team": "Volleyball - 7th"}, source="athletics"), ["middle-school"])
        self.assertEqual(infer_audiences({"title": "Spring Donation Drive"}, source="custom"), both)

    def test_subject_helpers_cover_default_and_html_extraction(self):
        self.assertEqual(
            default_subject_for_date_range("March 9–15, 2026", has_arts=False),
            "Sports This Week: March 9 - 15",
        )
        self.assertEqual(
            default_subject_for_date_range("March 9–15, 2026", has_arts=True),
            "Sports and Performances This Week: March 9 - 15",
        )
        self.assertEqual(
            default_subject_for_date_range("March 9–15, 2026", has_arts=True, has_games=False),
            "Performances This Week: March 9 - 15",
        )
        self.assertEqual(
            default_subject_for_date_range("March 9–15, 2026", has_arts=False, has_games=False),
            "This Week at Kent Denver: March 9 - 15",
        )
        self.assertEqual(
            extract_subject('<html><head><meta name="has-arts-events" content="true"><title>Weekly Update (March 9–15, 2026)</title></head></html>'),
            "Sports and Performances This Week: March 9 - 15",
        )

    def test_outputs_use_audience_specific_copy_overrides(self):
        week = self._sample_week()
        week.copy_overrides = {"intro_text": "Shared summary"}
        week.copy_overrides_by_audience = {
            "middle-school": {**default_copy_overrides(), "intro_text": "Middle School schedule summary."},
            "upper-school": {**default_copy_overrides(), "intro_text": "Upper School away-heavy schedule summary."},
        }

        outputs = build_weekly_email_outputs(week, generate_games_module=_FakeGenerateGamesModule)

        self.assertIn("Middle School schedule summary.", outputs["middle-school"]["html"])
        self.assertIn("Upper School away-heavy schedule summary.", outputs["upper-school"]["html"])
        self.assertNotIn("Upper School away-heavy schedule summary.", outputs["middle-school"]["html"])
        self.assertEqual(
            extract_subject("<html><head><title>Plain Title</title></head></html>"),
            "Plain Title",
        )

    def test_build_weekly_email_outputs_counts_occurrences_and_applies_overrides(self):
        outputs = build_weekly_email_outputs(
            self._sample_week(),
            generate_games_module=_FakeGenerateGamesModule,
            icon_base_url="https://assets.example.test",
        )

        self.assertEqual(outputs["middle-school"]["subject"], "Middle School Highlights")
        self.assertEqual(outputs["upper-school"]["default_subject"], "Sports and Performances This Week: 2026-03-09 - 2026-03-15")
        self.assertEqual(outputs["middle-school"]["source_event_count"], 1)
        self.assertEqual(outputs["middle-school"]["rendered_occurrence_count"], 3)
        self.assertEqual(outputs["upper-school"]["source_event_count"], 2)
        self.assertEqual(outputs["upper-school"]["rendered_occurrence_count"], 4)
        self.assertIn("https://assets.example.test", outputs["upper-school"]["html"])
        self.assertIn("Varsity Soccer", outputs["upper-school"]["html"])


if __name__ == "__main__":
    unittest.main()
