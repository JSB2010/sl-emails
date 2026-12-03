import unittest
from datetime import date, datetime
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from sl_emails.ingest import generate_games


def _response(html: str) -> Mock:
    response = Mock()
    response.content = html.encode("utf-8")
    response.text = html
    response.raise_for_status.return_value = None
    return response


def _game_row(team: str, opponent: str, date: str, *, time: str = "4:00 PM", location: str = "Main Gym", advantage: str = "Home") -> str:
    return (
        "<tr>"
        f"<td>{team}</td>"
        f"<td>vs. {opponent}</td>"
        f"<td>{date}</td>"
        f"<td>{time}</td>"
        f"<td>{location}</td>"
        f"<td>{advantage}</td>"
        "</tr>"
    )


class _FakeDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 3, 4, 12, 0, 0)


class _FakeDtStart:
    def __init__(self, value):
        self.dt = value


class _FakeCalendar:
    def __init__(self, components):
        self._components = components

    def walk(self):
        return list(self._components)


class _FakeComponent:
    name = "VEVENT"

    def __init__(self, *, summary="Untitled Event", location="TBA", dtstart=None):
        self._data = {"summary": summary, "location": location, "dtstart": dtstart}

    def get(self, key, default=None):
        value = self._data.get(key, default)
        if isinstance(value, Exception):
            raise value
        return value


class AthleticsLoadMoreTests(unittest.TestCase):
    def tearDown(self):
        shutil.rmtree(Path("mar16"), ignore_errors=True)

    def test_parse_games_from_soup_accepts_load_more_fragment_without_header(self):
        soup = BeautifulSoup(
            f"<table><tbody>{_game_row('Baseball - Varsity', 'Colorado Academy', 'Mar 17 2026')}</tbody></table>",
            "html.parser",
        )

        games, latest_date = generate_games.parse_games_from_soup(soup, "2026-03-16", "2026-03-22")

        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].team, "Baseball - Varsity")
        self.assertEqual(latest_date.isoformat(), "2026-03-17")

    @patch("sl_emails.ingest.generate_games.requests.get")
    def test_scrape_athletics_schedule_uses_finalsite_load_more_endpoint(self, mock_get):
        initial_html = f"""
        <html>
          <body data-pageid="1626">
            <div class="fsElement fsAthleticsEvent" id="fsEl_39786">
              <table>
                <tbody>
                  <tr><th>Team</th><th>Opponent</th><th>Date</th><th>Time</th><th>Location</th><th>Advantage</th></tr>
                  {_game_row('Baseball - Varsity', 'Colorado Academy', 'Mar 10 2026')}
                  <tr class="fsLoadMoreButtonRow"><td colspan="6"><button class="fsLoadMoreButton" data-start-row="26">Load More</button></td></tr>
                </tbody>
              </table>
            </div>
          </body>
        </html>
        """
        load_more_html = f"""
        <div class="fsElement fsAthleticsEvent" id="fsEl_39786">
          <table>
            <tbody>
              {_game_row('Girls Soccer - Varsity', 'Denver South', 'Mar 17 2026', advantage='Away')}
            </tbody>
          </table>
        </div>
        """
        mock_get.side_effect = [_response(initial_html), _response(load_more_html)]

        games = generate_games.scrape_athletics_schedule("2026-03-09", "2026-03-20")

        self.assertEqual([game.team for game in games], ["Baseball - Varsity", "Girls Soccer - Varsity"])
        self.assertEqual(mock_get.call_count, 2)
        _, first_kwargs = mock_get.call_args_list[0]
        second_args, second_kwargs = mock_get.call_args_list[1]
        self.assertEqual(first_kwargs["headers"], generate_games.build_kent_denver_headers())
        self.assertEqual(second_args[0], "https://www.kentdenver.org/fs/elements/39786")
        self.assertEqual(
            second_kwargs["params"],
            {
                "is_load_more": "true",
                "page_id": "1626",
                "parent_id": "39786",
                "start_row": "26",
            },
        )

    @patch("sl_emails.ingest.generate_games.requests.get")
    def test_blocked_schedule_uses_school_calendar_and_its_pagination(self, mock_get):
        forbidden = Mock()
        forbidden.raise_for_status.side_effect = generate_games.requests.HTTPError("403 Forbidden")
        calendar_html = f"""
        <body data-pageid="1608">
          <table><tr><td>Unrelated calendar table</td></tr></table>
          <div class="fsAthleticsEvent" id="fsEl_52634">
            <table class="fsEventTable">
              {_game_row('Baseball - Varsity', 'Colorado Academy', 'Mar 17 2026')}
              <tr><td><button class="fsLoadMoreButton" data-start-row="26">Load More</button></td></tr>
            </table>
          </div>
        </body>
        """
        next_page_html = f"""
        <table>
          {_game_row('Girls Soccer - Varsity', 'Denver South', 'Mar 17 2026', advantage='Away')}
        </table>
        """
        mock_get.side_effect = [forbidden, forbidden, _response(calendar_html), _response(next_page_html)]

        games = generate_games.scrape_athletics_schedule("2026-03-17", "2026-03-17")

        self.assertEqual([game.team for game in games], ["Baseball - Varsity", "Girls Soccer - Varsity"])
        self.assertEqual(
            [call.args[0] for call in mock_get.call_args_list],
            [
                generate_games.ATHLETICS_SCHEDULE_URL,
                "https://www.kentdenver.org/fs/elements/39786",
                generate_games.ATHLETICS_CALENDAR_URL,
                "https://www.kentdenver.org/fs/elements/52634",
            ],
        )
        self.assertEqual(
            mock_get.call_args.kwargs["params"],
            {"is_load_more": "true", "page_id": "1608", "parent_id": "52634", "start_row": "26"},
        )

    @patch("sl_emails.ingest.generate_games.requests.get")
    def test_missing_fallback_athletics_table_is_a_source_failure(self, mock_get):
        mock_get.side_effect = [
            generate_games.requests.HTTPError("403 Forbidden"),
            generate_games.requests.HTTPError("403 Forbidden"),
            _response("<html><table><tr><td>Other school events</td></tr></table></html>"),
        ]

        with self.assertRaisesRegex(RuntimeError, "403 Forbidden.*School calendar fallback failed.*No athletics table"):
            generate_games.scrape_athletics_schedule("2026-03-17", "2026-03-17")

    def test_cloudflare_failure_logs_ray_id_without_response_body(self):
        response = generate_games.requests.Response()
        response.status_code = 403
        response.reason = "Forbidden"
        response.url = generate_games.ATHLETICS_SCHEDULE_URL
        response.headers.update({"CF-Ray": "example-ray-DEN", "CF-Mitigated": "challenge"})

        with (
            patch.object(generate_games.requests, "get", return_value=response),
            patch("builtins.print") as log,
            self.assertRaisesRegex(RuntimeError, "403 Client Error: Forbidden"),
        ):
            generate_games.scrape_athletics_schedule_with_load_more("2026-03-17", "2026-03-17")

        log.assert_called_once_with(
            "Athletics Cloudflare response: HTTP 403 cf-ray='example-ray-DEN' "
            f"cf-mitigated='challenge' url={generate_games.ATHLETICS_SCHEDULE_URL!r}"
        )

    @patch("sl_emails.ingest.generate_games.requests.get")
    def test_blocked_schedule_reads_the_public_widget_from_its_first_row(self, mock_get):
        widget_html = f"""
        <table>
          {_game_row('Baseball - Varsity', 'Colorado Academy', 'Mar 17 2026')}
          {_game_row('Baseball - Varsity', 'Other School', 'Mar 18 2026')}
          <tr><td><button class="fsLoadMoreButton" data-start-row="26">Load More</button></td></tr>
        </table>
        """
        mock_get.side_effect = [generate_games.requests.HTTPError("403 Forbidden"), _response(widget_html)]

        games = generate_games.scrape_athletics_schedule("2026-03-17", "2026-03-17")

        self.assertEqual([game.opponent for game in games], ["Colorado Academy"])
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(mock_get.call_args.args[0], "https://www.kentdenver.org/fs/elements/39786")
        self.assertEqual(
            mock_get.call_args.kwargs["params"],
            {"is_load_more": "true", "page_id": "1626", "parent_id": "39786", "start_row": "1"},
        )

    def test_helper_renderers_configs_and_parsers_cover_fallbacks(self):
        icon_img = generate_games.build_icon_html("calendar-days", "Calendar Icon", size=18, icon_base_url="https://example.test")
        icon_fallback = generate_games.build_icon_html("", "Basketball", size=18)
        self.assertIn("https://example.test/static/icons/calendar.svg", icon_img)
        self.assertIn(">B</span>", icon_fallback)
        self.assertEqual(generate_games.escape_html('A&B "quoted"'), "A&amp;B &quot;quoted&quot;")
        self.assertEqual(generate_games.format_copy_html("Line 1\nLine 2"), "Line 1<br />Line 2")

        self.assertEqual(generate_games.split_team_name("Girls' Soccer - Varsity"), ("Girls' Soccer", "Varsity"))
        self.assertEqual(generate_games.split_team_name("Spring Concert"), ("Spring Concert", ""))
        self.assertEqual(
            generate_games.split_matchup("Cherry Creek H.S.,CHSAA State Semifinals"),
            ("Cherry Creek H.S.", "CHSAA State Semifinals"),
        )
        self.assertEqual(generate_games.split_matchup("vs. League Tournament #3"), ("", "League Tournament #3"))
        self.assertTrue(generate_games.is_postseason("CHSAA State Quarterfinals"))
        self.assertFalse(generate_games.is_postseason("Front Range Christian"))
        self.assertEqual(generate_games.format_event_time("5:45PM"), "5:45 PM")
        self.assertEqual(generate_games.format_event_time("TBD"), "TBA")
        self.assertEqual(generate_games.format_event_time("All Day"), "All Day")
        self.assertEqual(generate_games.format_event_time("4:00PM-6:00PM"), "4:00 PM–6:00 PM")
        self.assertEqual(generate_games.event_time_sort_key("4:00PM-6:00PM"), generate_games.event_time_sort_key("4:00 PM"))
        self.assertEqual(generate_games.split_matchup("Titan Scramble"), ("", "Titan Scramble"))
        self.assertLess(generate_games.event_time_sort_key("All Day"), generate_games.event_time_sort_key("9:00 AM"))
        self.assertLess(generate_games.event_time_sort_key("11:30 AM"), generate_games.event_time_sort_key("12:15 PM"))
        self.assertGreater(generate_games.event_time_sort_key("TBA"), generate_games.event_time_sort_key("11:00 PM"))

        game = generate_games.Game("Baseball - Varsity", "CA", "Mar 10 2026", "4:00 PM", "Main Gym", True, "baseball", icon="star")
        away_game = generate_games.Game("Unknown Team", "CA", "Mar 10 2026", "4:00 PM", "Main Gym", False, "unknown")
        event = generate_games.Event("Spring Concert", "Mar 11 2026", "7:00 PM", "PAC", "music", icon="sparkles")
        school_event = generate_games.Event("Community Gathering", "Mar 11 2026", "All Day", "Campus", "community")
        self.assertEqual(game.get_sport_config()["icon"], "star")
        self.assertEqual(away_game.get_sport_config()["icon"], generate_games.DEFAULT_SPORT_CONFIG["icon"])
        self.assertEqual(game.get_home_away_style()["text"], "Home")
        self.assertEqual(away_game.get_home_away_style()["text"], "Away")
        self.assertEqual(event.get_sport_config()["icon"], "sparkles")
        self.assertEqual(school_event.get_sport_config()["icon"], generate_games.SCHOOL_EVENT_CONFIG["community"]["icon"])
        self.assertEqual(event.get_home_away_style()["text"], "Event")

    def test_parse_and_collection_helpers_cover_edge_cases(self):
        no_table_soup = BeautifulSoup("<div>No table</div>", "html.parser")
        self.assertEqual(generate_games.parse_games_from_soup(no_table_soup, "2026-03-09", "2026-03-15"), ([], None))

        soup = BeautifulSoup(
            (
                "<table><tbody>"
                f"{_game_row('Girls Soccer - Varsity', 'Denver South', 'Mar172026', advantage='Away')}"
                f"{_game_row('Track and Field', 'League Meet', 'Apr102026-Apr112026')}"
                f"{_game_row('Broken Date Team', 'Opponent', 'NotADate')}"
                "<tr><td>Short</td></tr>"
                "</tbody></table>"
            ),
            "html.parser",
        )
        games, latest_date = generate_games.parse_games_from_soup(soup, "2026-03-16", "2026-04-12")
        self.assertEqual([game.team for game in games], ["Girls Soccer - Varsity", "Track and Field"])
        self.assertFalse(games[0].is_home)
        self.assertEqual(games[1].date, "Apr 10 2026")
        self.assertEqual(latest_date.isoformat(), "2026-04-10")

        duplicate = generate_games.Game("Girls Soccer - Varsity", "Denver South", "Mar 17 2026", "4:00 PM", "Main Gym", False, "soccer")
        unique = generate_games.Game("Baseball - Varsity", "Colorado Academy", "Mar 18 2026", "4:00 PM", "Main Gym", True, "baseball")
        combined = generate_games.extend_unique_games([duplicate], [duplicate, unique])
        self.assertEqual([game.team for game in combined], ["Girls Soccer - Varsity", "Baseball - Varsity"])

        context_html = """
        <html><body data-pageid="1626">
          <div class="fsElement fsAthleticsEvent" id="fsEl_39786">
            <table><tbody><tr><td>ok</td></tr></tbody></table>
            <button class="fsLoadMoreButton" data-start-row="26">Load More</button>
          </div>
        </body></html>
        """
        context_soup = BeautifulSoup(context_html, "html.parser")
        self.assertEqual(
            generate_games.extract_load_more_context(context_soup, context_html),
            {"page_id": "1626", "element_id": "39786", "start_row": "26"},
        )
        self.assertIsNone(generate_games.extract_load_more_context(BeautifulSoup("<table></table>", "html.parser"), "<html></html>"))

    @patch("sl_emails.ingest.generate_games.requests.get")
    def test_stage1_stage2_and_arts_fetch_cover_success_and_failure_paths(self, mock_get):
        stage1_html = f"<table><tbody>{_game_row('Baseball - Varsity', 'Colorado Academy', 'Mar 20 2026')}</tbody></table>"
        mock_get.return_value = _response(stage1_html)
        direct_games = generate_games.scrape_athletics_schedule("2026-03-16", "2026-03-20")
        self.assertEqual(len(direct_games), 1)

        initial_html = "<html><body><table><tbody></tbody></table></body></html>"
        mock_get.side_effect = [_response(initial_html)]
        result = generate_games.scrape_athletics_schedule_with_load_more("2026-03-16", "2026-03-20")
        self.assertEqual(result, [])

        with patch("sl_emails.ingest.generate_games.requests.get", side_effect=generate_games.requests.RequestException("load more failed")):
            with self.assertRaises(RuntimeError):
                generate_games.scrape_athletics_schedule_with_load_more("2026-03-16", "2026-03-20")

        arts_response = Mock()
        arts_response.raise_for_status.return_value = None
        arts_response.content = b"BEGIN:VCALENDAR"
        datetime_component = _FakeComponent(
            summary="Spring Concert",
            location="PAC",
            dtstart=_FakeDtStart(datetime(2026, 3, 18, 19, 0)),
        )
        date_component = _FakeComponent(
            summary="Community Advisory",
            location="Campus Center",
            dtstart=_FakeDtStart(date(2026, 3, 19)),
        )
        broken_component = _FakeComponent(summary=ValueError("bad component"))
        with (
            patch("sl_emails.ingest.generate_games.requests.get", return_value=arts_response),
            patch("sl_emails.ingest.generate_games.Calendar.from_ical", return_value=_FakeCalendar([datetime_component, date_component])),
        ):
            arts_events = generate_games.fetch_arts_events("2026-03-16", "2026-03-20")
        self.assertEqual([event.title for event in arts_events], ["Spring Concert", "Community Advisory"])
        self.assertEqual(arts_events[0].time, "7:00 PM")
        self.assertEqual(arts_events[1].time, "All Day")

        with (
            patch("sl_emails.ingest.generate_games.requests.get", return_value=arts_response),
            patch("sl_emails.ingest.generate_games.Calendar.from_ical", return_value=_FakeCalendar([datetime_component, broken_component])),
            self.assertRaisesRegex(RuntimeError, "Arts calendar event could not be parsed"),
        ):
            generate_games.fetch_arts_events("2026-03-16", "2026-03-20")

        with patch("sl_emails.ingest.generate_games.requests.get", side_effect=generate_games.requests.RequestException("ical down")):
            with self.assertRaises(RuntimeError):
                generate_games.fetch_arts_events("2026-03-16", "2026-03-20")

    def test_date_category_priority_and_card_helpers_cover_branching_logic(self):
        with patch("sl_emails.ingest.generate_games.datetime", _FakeDateTime):
            self.assertEqual(generate_games.get_current_week(), ("2026-03-02", "2026-03-08"))
            self.assertEqual(generate_games.get_next_week(), ("2026-03-09", "2026-03-15"))

        self.assertEqual(generate_games.extract_sport_from_team("XC Varsity"), "cross country")
        self.assertEqual(generate_games.extract_sport_from_team("Track and Field"), "track")
        self.assertEqual(generate_games.extract_sport_from_team("Mystery Team"), "other")
        self.assertEqual(generate_games.extract_arts_category("Spring Music Concert"), "music")
        self.assertEqual(generate_games.extract_arts_category("Unknown Showcase"), "showcase")
        self.assertTrue(generate_games.is_middle_school_game("Middle School Soccer"))
        self.assertFalse(generate_games.is_middle_school_game("Varsity Soccer"))
        self.assertTrue(generate_games.is_varsity_game("Varsity Soccer"))
        self.assertFalse(generate_games.is_varsity_game("JV Soccer"))
        self.assertFalse(generate_games.is_varsity_game("Middle School Soccer"))
        self.assertTrue(generate_games.is_varsity_game("Girls Tennis"))

        home_game = generate_games.Game("Middle School Soccer", "CA", "Mar 17 2026", "4:00 PM", "Main Gym", True, "soccer", description="Bring signs", link="https://example.test")
        away_game = generate_games.Game("JV Soccer", "CA", "Mar 18 2026", "5:00 PM", "Main Gym", False, "soccer")
        arts_event = generate_games.Event("Spring Concert", "Mar 19 2026", "7:00 PM", "PAC", "music", description="Doors at 6:30", link="https://example.test")

        self.assertEqual(generate_games.email_event_lines(home_game), ("Middle School Soccer", "", "vs. CA · Main Gym"))
        self.assertEqual(
            generate_games.email_event_lines(generate_games.Game("Field Hockey - JV", "Colorado Academy", "Mar 18 2026", "4:00PM", "Colorado Academy", False, "field hockey")),
            ("Field Hockey", "JV", "at Colorado Academy"),
        )
        self.assertEqual(
            generate_games.email_event_lines(generate_games.Game("Volleyball - Varsity", "CHSAA Regional Tournament", "Mar 18 2026", "TBD", "TBA", False, "volleyball")),
            ("Volleyball", "Varsity", "CHSAA Regional Tournament · Location TBA"),
        )
        self.assertEqual(generate_games.email_event_lines(arts_event), ("Spring Concert", "", "Music · PAC"))
        # The athletics site's "On Campus" is the host's campus: an away game there is at the opponent.
        self.assertEqual(
            generate_games.email_event_lines(generate_games.Game("Girls' Tennis - Varsity", "Cherry Creek H.S.", "Apr 07 2026", "4:00PM", "On Campus", False, "tennis")),
            ("Girls' Tennis", "Varsity", "at Cherry Creek H.S."),
        )
        self.assertEqual(
            generate_games.email_event_lines(generate_games.Game("Boys' Lacrosse - Varsity", "CHSAA State 1st Round", "May 06 2026", "TBD", "On Campus", False, "lacrosse")),
            ("Boys' Lacrosse", "Varsity", "CHSAA State 1st Round · Location TBA"),
        )
        self.assertEqual(
            generate_games.email_event_lines(generate_games.Game("Football - Middle School", "Cherry Hills Christian MS", "Sep 17 2026", "4:00PM", "On Campus", True, "football")),
            ("Football", "Middle School", "vs. Cherry Hills Christian MS · On Campus"),
        )

        middle, upper = generate_games.separate_games_by_school([home_game, away_game, arts_event])
        self.assertEqual([event.team for event in middle], ["Middle School Soccer"])
        self.assertEqual([event.team for event in upper], ["JV Soccer", "Spring Concert"])

        missing = generate_games.get_missing_weekdays(
            {"Mar 17 2026": [home_game], "Mar 19 2026": [arts_event], "bad-date": [away_game]},
            "2026-03-16",
            "2026-03-20",
        )
        self.assertEqual(missing, ["Mar 18 2026"])
        self.assertEqual(generate_games.format_date_range("2026-03-16", "2026-03-20"), "March 16–20, 2026")
        self.assertEqual(generate_games.format_date_range("2026-03-30", "2026-04-02"), "March 30–April 02, 2026")
        self.assertEqual(generate_games.format_date_range("2025-12-29", "2026-01-02"), "December 29, 2025–January 02, 2026")

        highlight_week = [
            generate_games.Game("Field Hockey - Varsity", "CHSAA State Championship", "Mar 18 2026", "7:00PM", "Legacy Stadium", False, "field hockey"),
            generate_games.Game("Football - Varsity", "Platte Canyon", "Mar 20 2026", "7:00PM", "Stadium", True, "football"),
            generate_games.Game("Soccer - JV", "Rival", "Mar 16 2026", "4:00PM", "Field", True, "soccer"),
            generate_games.Game("Tennis - Varsity", "Rival", "Mar 17 2026", "3:30PM", "Rival", False, "tennis"),
            generate_games.Event("Fall Play", "Mar 19 2026", "6:30 PM", "Theater", "theater"),
            generate_games.Event("Fall Play", "Mar 20 2026", "6:30 PM", "Theater", "theater"),
        ]
        highlights = generate_games.pick_email_highlights(highlight_week, is_middle_school=False)
        self.assertEqual(
            [(getattr(item, "team", ""), label) for item, label in highlights],
            [("Field Hockey - Varsity", ""), ("Fall Play", "Thu–Fri"), ("Football - Varsity", "")],
        )
        self.assertEqual(generate_games.pick_email_highlights(highlight_week[:4], is_middle_school=False), [])

        month_turn = generate_games.generate_html_email(
            generate_games.group_games_by_date([
                generate_games.Game("Soccer - JV", "Rival", "Sep 30 2026", "4:00PM", "Field", True, "soccer"),
                generate_games.Game("Soccer - JV", "Rival", "Oct 01 2026", "4:00PM", "Field", True, "soccer"),
            ]),
            "September 28–October 04, 2026",
            "Soccer",
            "2026-09-28",
            "2026-10-04",
            "Upper School",
        )
        self.assertEqual(month_turn.count('font-weight:600;">Oct</span>'), 1)
        self.assertNotIn('font-weight:600;">Sep</span>', month_turn)

    def test_worth_the_trip_scores_follow_the_rules(self):
        def game(team, opponent, date="Sep 22 2026", time="4:00PM", home=True, sport="soccer", description=""):
            return generate_games.Game(team, opponent, date, time, "DeSo Field" if home else opponent, home, sport, description=description)

        def score(item, middle=False, homecoming=False):
            return generate_games.highlight_score(item, is_middle_school=middle, homecoming_week=homecoming)

        bar = generate_games.EMAIL_HIGHLIGHT_MIN_SCORE
        home_game = game("Boys' Soccer - Varsity", "Peak to Peak")
        # Only first-team varsity counts for Upper School; scrimmages and fun runs never count.
        self.assertEqual(score(game("Boys' Soccer - JV", "Peak to Peak")), 0)
        self.assertEqual(score(game("Boys' Tennis - Varsity 2", "Colorado Academy", sport="tennis")), 0)
        self.assertEqual(score(game("Boys' Soccer - Varsity", "Scrimmage-Cherry Creek")), 0)
        self.assertEqual(score(game("Cross Country - Middle School", "Fun Run,Graland", sport="cross country"), middle=True), 0)
        # A home varsity game clears the bar; the same game away does not, unless it is the rival.
        self.assertGreaterEqual(score(home_game), bar)
        self.assertLess(score(game("Boys' Soccer - Varsity", "Peak to Peak", home=False)), bar)
        self.assertGreaterEqual(score(game("Boys' Soccer - Varsity", "Colorado Academy", home=False)), bar)
        self.assertGreater(score(game("Boys' Soccer - Varsity", "Colorado Academy")), score(home_game))
        # Evenings and weekends beat school-day afternoons; homecoming weekend adds to home games.
        self.assertGreater(score(game("Boys' Soccer - Varsity", "Peak to Peak", time="6:00PM")), score(home_game))
        self.assertGreater(score(game("Boys' Soccer - Varsity", "Peak to Peak", date="Sep 26 2026")), score(home_game))
        football = game("Football - Varsity", "Standley Lake", date="Sep 26 2026", time="1:00PM", sport="football")
        self.assertEqual(score(football, homecoming=True) - score(football), 15)
        # The postseason outranks the regular season, deeper rounds more so; league tournaments don't count.
        semifinal = game("Field Hockey - Varsity", "Cherry Creek H.S.,CHSAA State Semifinals", home=False, sport="field hockey")
        regional = game("Volleyball - Varsity", "CHSAA Regional Tournament", time="TBD", home=False, sport="volleyball")
        self.assertGreater(score(semifinal), score(regional))
        self.assertGreater(score(regional), score(home_game))
        self.assertGreaterEqual(score(game("Cross Country - Varsity/JV", "CHSAA State Meet", home=False, sport="cross country")), bar)
        self.assertLess(score(game("Girls' Golf - Varsity", "Metro League Tournament", home=False, sport="golf")), bar)
        # Tournaments Kent Denver hosts count; someone else's invitational does not.
        self.assertGreaterEqual(score(game("Volleyball - Varsity", "Sun Devil Invitational", date="Sep 19 2026", sport="volleyball")), bar)
        self.assertLess(score(game("Cross Country - Varsity/JV", "Liberty Bell Invitational", date="Sep 19 2026", home=False, sport="cross country")), bar)
        # A named occasion in the schedule or the staff description lifts a game.
        senior_night = game("Boys' Soccer - Varsity", "Peak to Peak", description="Senior Night: wear white")
        self.assertEqual(generate_games.special_occasion(senior_night), "Senior Night")
        self.assertGreater(score(senior_night), score(home_game))
        # Every show counts, evening and weekend ones most; exhibit markers, webinars, and conferences never do.
        evening_show = generate_games.Event("Halloween Concert", "Oct 29 2026", "6:30 PM", "SCA Lobby", "concert")
        school_day_show = generate_games.Event("5 Minute Max", "Oct 01 2026", "3:30 PM", "SCA Lobby", "performance")
        self.assertGreaterEqual(score(school_day_show), bar)
        self.assertGreater(score(evening_show), score(school_day_show))
        self.assertGreaterEqual(score(generate_games.Event("Faculty Art Show Reception", "Aug 28 2026", "4:30 PM", "SCA Lobby", "art")), bar)
        self.assertEqual(score(generate_games.Event("Faculty Art Show Opens", "Aug 19 2026", "All Day", "SCA Lobby", "art")), 0)
        self.assertEqual(score(generate_games.Event("Theatre Education Symposium", "Oct 09 2026", "7:00 AM", "DC Upper", "theatre")), 0)
        self.assertEqual(score(generate_games.Event("Spring Donation Drive", "Mar 17 2026", "6:00 PM", "Kent Denver", "school event")), 0)

    def test_worth_the_trip_picks_one_entry_per_team_and_keeps_a_show(self):
        playoff_week = [
            generate_games.Game("Field Hockey - Varsity", "Cherry Creek,CHSAA State Semifinals", "Mar 16 2026", "5:45PM", "Legacy Stadium", False, "field hockey"),
            generate_games.Game("Field Hockey - Varsity", "CHSAA State Championship", "Mar 18 2026", "7:00PM", "Legacy Stadium", False, "field hockey"),
            generate_games.Game("Boys' Soccer - Varsity", "CHSAA State 2nd Round,Battle Mountain", "Mar 18 2026", "2:30PM", "DeSo Field", True, "soccer"),
            generate_games.Game("Boys' Soccer - Varsity", "CHSAA State Quarterfinals", "Mar 21 2026", "TBD", "DeSo Field", True, "soccer"),
            generate_games.Game("Volleyball - Varsity", "CHSAA Regional Tournament", "Mar 21 2026", "TBD", "TBA", False, "volleyball"),
        ]
        picked = generate_games.pick_email_highlights(playoff_week, is_middle_school=False)
        # Later rounds that hinge on this week's results give way to each team's confirmed game.
        self.assertEqual(
            [(item.team, item.date) for item, _ in picked],
            [("Field Hockey - Varsity", "Mar 16 2026"), ("Boys' Soccer - Varsity", "Mar 18 2026"), ("Volleyball - Varsity", "Mar 21 2026")],
        )
        picked_with_play = generate_games.pick_email_highlights(
            playoff_week + [generate_games.Event("Fall Play", "Mar 19 2026", "6:30 PM", "Theater", "theater")],
            is_middle_school=False,
        )
        self.assertIn("Fall Play", [item.team for item, _ in picked_with_play])
        self.assertEqual(len(picked_with_play), 3)

        homecoming = [
            generate_games.Event("Homecoming Outdoor Concert", "Sep 24 2026", "11:00 AM", "SA Vault", "concert"),
            generate_games.Game("Boys' Tennis - Varsity 2", "Colorado Academy", "Sep 26 2026", "9:00AM", "Tennis Courts", True, "tennis"),
            generate_games.Game("Field Hockey - Varsity", "Colorado Academy", "Sep 26 2026", "10:00AM", "Horn Family Field", True, "field hockey"),
            generate_games.Game("Football - Varsity", "Standley Lake", "Sep 26 2026", "1:00PM", "DeSo Field", True, "football"),
            generate_games.Game("Volleyball - Varsity", "Colorado Academy", "Sep 25 2026", "6:15PM", "Yates Pavilion", True, "volleyball"),
            generate_games.Game("Boys' Soccer - Varsity", "Peak to Peak", "Sep 22 2026", "4:00PM", "DeSo Field", True, "soccer"),
            generate_games.Game("Soccer - JV", "Rival", "Sep 23 2026", "4:00PM", "Field", False, "soccer"),
        ]
        self.assertEqual(
            [item.team for item, _ in generate_games.pick_email_highlights(homecoming, is_middle_school=False)],
            ["Volleyball - Varsity", "Field Hockey - Varsity", "Football - Varsity"],
        )

        middle_week = [
            generate_games.Game("Volleyball - 6th", "Colorado Academy", "Sep 23 2026", "3:30PM", "Gym", True, "volleyball"),
            generate_games.Game("Volleyball - 7th", "Colorado Academy", "Sep 23 2026", "4:30PM", "Gym", True, "volleyball"),
            generate_games.Game("Volleyball - 8th", "Colorado Academy", "Sep 23 2026", "5:30PM", "Gym", True, "volleyball"),
            generate_games.Game("Field Hockey - 6th/7th", "Colorado Academy", "Sep 24 2026", "4:30PM", "Colorado Academy", False, "field hockey"),
            generate_games.Game("Field Hockey - 7th/8th", "Colorado Academy", "Sep 24 2026", "4:30PM", "Colorado Academy", False, "field hockey"),
            generate_games.Game("Football - Middle School", "The Academy", "Sep 23 2026", "4:00PM", "The Academy", False, "football"),
        ]
        # One entry per sport; a tie goes to the older grade.
        self.assertEqual(
            [item.team for item, _ in generate_games.pick_email_highlights(middle_week, is_middle_school=True)],
            ["Volleyball - 8th", "Field Hockey - 7th/8th"],
        )

    def test_worth_the_trip_folds_tournaments_and_show_nights(self):
        week = [
            generate_games.Game("Girls' Basketball - Varsity", "Sun Devil Invitational,Coronado High School", "Dec 10 2026", "7:00PM", "Yates Pavilion", True, "basketball"),
            generate_games.Game("Girls' Basketball - Varsity", "Sun Devil Invitational,Evergreen H.S.", "Dec 11 2026", "7:00PM", "Yates Pavilion", True, "basketball"),
            generate_games.Game("Girls' Basketball - Varsity", "Sun Devil Invitational,Westminster High School", "Dec 12 2026", "1:00PM", "Yates Pavilion", True, "basketball"),
            generate_games.Event("Spring Music Showcase: Soular Wave, Roots", "Dec 10 2026", "6:30 PM", "Anschutz Family Theater", "music"),
            generate_games.Event("Spring Music Showcase: The 303, Bassline", "Dec 11 2026", "6:30 PM", "Anschutz Family Theater", "music"),
            generate_games.Event("Visual Arts Showcase Opens", "Dec 08 2026", "All Day", "Lobby", "visual"),
        ]
        picks = generate_games.pick_email_highlights(week, is_middle_school=False)
        self.assertEqual([(item.team, label) for item, label in picks], [("Spring Music Showcase", "Thu–Fri"), ("Girls' Basketball - Varsity", "Thu–Sat")])
        tournament = picks[1][0]
        self.assertEqual(tournament.opponent, "Sun Devil Invitational")
        self.assertEqual(week[0].opponent, "Sun Devil Invitational,Coronado High School")
        self.assertEqual(generate_games.email_event_lines(tournament)[2], "Sun Devil Invitational · Yates Pavilion")

        senior_night = generate_games.Game("Boys' Soccer - Varsity", "Peak to Peak", "Dec 09 2026", "4:00PM", "DeSo Field", True, "soccer", description="senior night")
        html = generate_games.generate_html_email(
            generate_games.group_games_by_date([senior_night] + week[:3] + [generate_games.Game("Soccer - JV", "Rival", "Dec 08 2026", "4:00PM", "Field", True, "soccer")]),
            "December 07–13, 2026",
            "Basketball",
            "2026-12-07",
            "2026-12-13",
            "Upper School",
        )
        # A named occasion from the description reaches the highlight line, which omits descriptions.
        self.assertIn("vs.&nbsp;Peak&nbsp;to&nbsp;Peak, Senior&nbsp;Night", html)

    def test_generate_html_email_and_main_cover_render_and_cli_paths(self):
        game = generate_games.Game("Varsity Soccer", "Front Range", "Mar 17 2026", "4:00 PM", "Main Field", True, "soccer")
        event = generate_games.Event("Spring Concert", "Mar 19 2026", "7:00 PM", "PAC", "music")
        extra = generate_games.Game("JV Soccer", "Rival", "Mar 17 2026", "5:00 PM", "Aux Field", False, "soccer")
        tennis = generate_games.Game("Girls' Tennis - Varsity", "Rival", "Mar 20 2026", "3:30 PM", "Courts", True, "tennis")
        golf = generate_games.Game("Boys' Golf - Varsity", "League Tournament #2", "Mar 20 2026", "TBD", "TBA", False, "golf")
        grouped = generate_games.group_games_by_date([game, extra, event, tennis, golf])
        html = generate_games.generate_html_email(
            grouped,
            "March 16–20, 2026",
            "Music, Soccer",
            "2026-03-16",
            "2026-03-20",
            "Upper School",
            heading="Custom Heading",
            intro_note="Bring a friend.\nDoors open early.",
            email_subject="Weekly Digest",
            copy_overrides={
                "hero_text": "A custom hero line",
                "intro_title": "Custom intro",
                "intro_text": "The week ahead.",
                "spotlight_label": "Featured",
                "schedule_label": "Lineup",
                "also_on_schedule_label": "More to know",
                "empty_day_template": "Nothing on {weekday}.",
                "cta_eyebrow": "Plan ahead",
                "cta_title": "Support students",
                "cta_text": "Show up if you can.",
            },
            icon_base_url="https://example.test",
        )
        self.assertIn("Custom Heading", html)
        self.assertIn("A custom hero line", html)
        self.assertIn("Custom intro", html)
        self.assertIn("Bring a friend.<br />Doors open early.", html)
        self.assertIn("Nothing on Wednesday.", html)
        self.assertIn("Featured", html)
        self.assertNotIn("More to know", html)
        self.assertIn("Support students", html)
        self.assertIn("Plan ahead.</strong> Show up if you can.", html)
        self.assertIn("Lineup", html)
        self.assertIn('meta name="has-arts-events" content="true"', html)
        self.assertIn("League&nbsp;Tournament&nbsp;#2 · Location&nbsp;TBA", html)
        self.assertNotIn("/static/icons", html)

        small_week = generate_games.generate_html_email(
            generate_games.group_games_by_date([game, extra]),
            "March 16–20, 2026",
            "Soccer",
            "2026-03-16",
            "2026-03-20",
            "Upper School",
            copy_overrides={"schedule_label": "Lineup", "spotlight_label": "Featured"},
        )
        self.assertIn("Lineup", small_week)
        self.assertNotIn("Featured", small_week)
        self.assertIn("This Week at <span", small_week)
        self.assertIn("<strong>2 events</strong> this week, 1 on campus.", small_week)
        self.assertIn("vs.&nbsp;Rival · Aux&nbsp;Field", small_week)
        self.assertNotIn("Note:", small_week)

        with TemporaryDirectory() as tempdir:
            output_dir = Path(tempdir) / "emails"
            middle_school_game = generate_games.Game("Middle School Soccer", "Front Range", "Mar 18 2026", "4:00 PM", "Main Field", True, "soccer")
            with (
                patch("sl_emails.ingest.athletics_ical.fetch_athletics_calendars", return_value=[game, middle_school_game]),
                patch("sl_emails.ingest.generate_games.fetch_arts_events", return_value=[event]),
                patch(
                    "sl_emails.ingest.generate_games.generate_html_email",
                    side_effect=lambda *args, **kwargs: f"<html>{args[5]}</html>",
                ),
                patch("sys.argv", ["generate_games.py", "--start-date", "2026-03-16", "--end-date", "2026-03-20", "--output-dir", str(output_dir)]),
            ):
                generate_games.main()

            ms_path = output_dir / "games-week-middle-school-mar16.html"
            us_path = output_dir / "games-week-upper-school-mar16.html"
            self.assertEqual(ms_path.read_text(encoding="utf-8"), "<html>Middle School</html>")
            self.assertEqual(us_path.read_text(encoding="utf-8"), "<html>Upper School</html>")

        with patch("sys.argv", ["generate_games.py", "--skip-html"]):
            with self.assertRaises(SystemExit):
                generate_games.main()

        with patch("sys.argv", ["generate_games.py", "--start-date", "2026-03-16"]):
            with self.assertRaises(SystemExit):
                generate_games.main()

        with TemporaryDirectory() as tempdir:
            no_events_dir = Path(tempdir) / "no-events"
            with (
                patch("sl_emails.ingest.athletics_ical.fetch_athletics_calendars", return_value=[]),
                patch("sl_emails.ingest.generate_games.fetch_arts_events", return_value=[]),
                patch(
                    "sys.argv",
                    [
                        "generate_games.py",
                        "--start-date",
                        "2026-03-16",
                        "--end-date",
                        "2026-03-20",
                        "--output-dir",
                        str(no_events_dir),
                    ],
                ),
            ):
                with self.assertRaises(SystemExit):
                    generate_games.main()

            self.assertFalse(no_events_dir.exists())

    def test_main_does_not_leave_empty_output_folder_when_no_events_are_found(self):
        with TemporaryDirectory() as tempdir:
            target_dir = Path(tempdir) / "mar16"
            with (
                patch("sl_emails.ingest.athletics_ical.fetch_athletics_calendars", return_value=[]),
                patch("sl_emails.ingest.generate_games.fetch_arts_events", return_value=[]),
                patch("sys.argv", ["generate_games.py", "--start-date", "2026-03-16", "--end-date", "2026-03-20", "--output-dir", str(target_dir)]),
            ):
                with self.assertRaises(SystemExit):
                    generate_games.main()

            self.assertFalse(target_dir.exists())


if __name__ == "__main__":
    unittest.main()
