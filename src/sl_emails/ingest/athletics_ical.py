"""Read the public team calendar subscriptions used by Kent Denver signage."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo

from icalendar import Calendar
import requests

from sl_emails.config import SIGNAGE_TIMEZONE
from sl_emails.ingest.generate_games import (
    Game,
    athletics_display_date,
    extend_unique_games,
    extract_sport_from_team,
    ical_end_date,
)


# Published through the Athletics RSS Feeds control on Schedules & Scores.
# Keep this list in sync with the school's public team subscription directory.
TEAM_IDS = (
    123, 126, 128, 133, 134, 137, 138, 140, 145, 146, 147, 151,
    152, 153, 155, 156, 157, 160, 161, 162, 164, 167, 168, 173,
    175, 178, 180, 181, 187, 198, 199, 200, 201, 202, 203, 204,
    205, 206, 207, 208, 209, 210, 211, 212, 213, 214, 215, 216,
    217, 218, 220, 223, 224, 226, 230, 232, 233, 237, 238, 239,
    241, 244, 251, 252, 253, 255, 256, 257, 258, 262, 263,
)
TEAM_CALENDAR_URL = "https://www.kentdenver.org/calendar/team_{team_id}.ics"
VENUE_SUFFIX = re.compile(r"\s*\((Home|Away|Neutral)\)$", re.IGNORECASE)
OPPONENT_PREFIX = re.compile(r"^(?:vs\.?|@)\s+", re.IGNORECASE)
DENVER = ZoneInfo(SIGNAGE_TIMEZONE)


def fetch_team_calendar(team_id: int, start: date, end: date) -> list[Game]:
    url = TEAM_CALENDAR_URL.format(team_id=team_id)
    try:
        try:
            response = requests.get(url, timeout=(6, 8))
        except (requests.ConnectionError, requests.Timeout):
            response = requests.get(url, timeout=(6, 8))
        response.raise_for_status()
        calendar = Calendar.from_ical(response.content)
        team = str(calendar.get("X-WR-CALNAME", "")).strip()
        if not team:
            raise ValueError("team name is missing")

        sport = extract_sport_from_team(team)
        games = []
        for event in calendar.walk("VEVENT"):
            starts = event.decoded("DTSTART")
            if isinstance(starts, datetime) and starts.tzinfo is not None:
                starts = starts.astimezone(DENVER)
            game_day = starts.date() if isinstance(starts, datetime) else starts
            if not start <= game_day <= end:
                continue

            occurrence_id = str(event.get("UID", "")).partition("@")[0]
            prefix, team_in_summary, matchup = str(event.get("SUMMARY", "")).partition(team)
            if not occurrence_id.isdecimal() or not team_in_summary:
                raise ValueError("event is missing its Finalsite occurrence ID or team name")
            venue = VENUE_SUFFIX.search(matchup)
            opponent = OPPONENT_PREFIX.sub("", VENUE_SUFFIX.sub("", matchup).strip()).lstrip(" -–—")
            game = Game(
                team=team,
                opponent=opponent,
                date=athletics_display_date(game_day),
                time=starts.strftime("%I:%M %p").lstrip("0") if isinstance(starts, datetime) else "All Day",
                location=str(event.get("LOCATION", "")).strip(),
                is_home=bool(venue and venue.group(1).casefold() == "home"),
                sport=sport,
            )
            game.source_id = f"athletics:{occurrence_id}"
            game.end_date = athletics_display_date(ical_end_date(event, starts))
            game.source_status = str(event.get("STATUS", "")).strip() or prefix.strip(" :-")
            game.source_metadata = {"occurrence_id": occurrence_id}
            games.append(game)
        return games
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"Athletics calendar for team {team_id} failed: {error}") from error


def fetch_athletics_calendars(start_date: str, end_date: str) -> list[Game]:
    """Return games after every team feed has been read successfully."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    pool = ThreadPoolExecutor(max_workers=4)
    futures = [pool.submit(fetch_team_calendar, team_id, start, end) for team_id in TEAM_IDS]
    try:
        results = {future: future.result() for future in as_completed(futures, timeout=40)}
    except TimeoutError as error:
        raise RuntimeError("Athletics team calendars did not all respond in time") from error
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return extend_unique_games([], [game for future in futures for game in results[future]])
