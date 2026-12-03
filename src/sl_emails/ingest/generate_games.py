#!/usr/bin/env python3
"""
Kent Denver Events Email Generator

Reads Kent Denver's athletics and arts calendar subscriptions to generate
professional weekly emails with advanced event prioritization, dynamic content variations,
and responsive design.

Features:
- Combined sports games and arts events in one email
- Event prioritization system (featured vs other events)
- Dynamic text variations that rotate weekly (12 variations each)
- Event-specific styling with enhanced visual hierarchy
- Mobile-responsive design with email client compatibility
- Automatic folder organization by week
- Missing day detection and smart section titles
- iCal feed parsing for arts events

Usage:
    python generate_games.py                                    # Next week in auto folder
    python generate_games.py --this-week                        # Current week
    python generate_games.py --start-date 2025-09-22 --end-date 2025-09-27
    python generate_games.py --output-dir testing               # Custom directory

Author: Jacob Barkin (jbarkin28@kentdenver.org)
Version: 3.0 - Added arts events integration via iCal feed
"""

import argparse
import copy
import html
import requests
from bs4 import BeautifulSoup
from datetime import date, datetime, timedelta
import re
from typing import List, Dict, Optional, Union
import sys
import os
from icalendar import Calendar
from zoneinfo import ZoneInfo

from sl_emails.config import FirestoreDraftPublishConfig, SIGNAGE_TIMEZONE
from sl_emails.domain.drive_times import DRIVE_TIME_ATTRIBUTION_HTML, NEARBY_VARSITY_MINUTES, drive_time_text
from sl_emails.domain.email_presets import (
    ARTS_CONFIG,
    DEFAULT_ARTS_CONFIG,
    DEFAULT_SCHOOL_EVENT_CONFIG,
    DEFAULT_SPORT_CONFIG,
    EMAIL_ARTS_MARKER_COLOR,
    EMAIL_DEFAULT_MARKER_COLOR,
    EMAIL_MARKER_COLORS,
    SCHOOL_EVENT_CONFIG,
    SPORT_CONFIG,
)
from sl_emails.domain.iconography import icon_public_url, normalize_icon_key
from sl_emails.domain.weekly import ARTS_NOTICE_PATTERN, athletics_status
from .firestore_drafts import build_week_draft_document, create_week_draft

ATHLETICS_SCHEDULE_URL = "https://www.kentdenver.org/athletics-wellness/schedules-and-scores"
ATHLETICS_CALENDAR_URL = "https://www.kentdenver.org/about-kent-denver/school-calendar"
ATHLETICS_LOAD_MORE_URL = "https://www.kentdenver.org/fs/elements/{element_id}"
ATHLETICS_SCHEDULE_WIDGET = {"page_id": "1626", "element_id": "39786", "start_row": "1"}
ATHLETICS_TABLE_SELECTOR = ".fsAthleticsEvent table.fsEventTable"
ATHLETICS_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
)
ATHLETICS_PAGE_ID_PATTERN = re.compile(r'data-pageid="(?P<page_id>\d+)"')

KDS_PRIMARY_LOGO_URL = (
    "https://askthekidz.smmall.cloud/_next/image?url=https%3A%2F%2Fnational.smmallcdn.net%2Faskthekidz%2F1773077145056%2FWhiteOutlineKD-Clear.png&w=3840&q=75"
)

def build_icon_html(icon_name: Optional[str], alt_text: str, size: int = 20, *, icon_base_url: str = "") -> str:
    """Return inline HTML for a small icon (local SVG asset or letter fallback)."""
    safe_alt_text = escape_html(alt_text)
    resolved_icon = normalize_icon_key(icon_name or "")
    if resolved_icon:
        icon_url = icon_public_url(resolved_icon, base_url=icon_base_url)
        return (
            f'<img src="{icon_url}" width="{size}" height="{size}" alt="{safe_alt_text}" '
            'style="display:inline-block;vertical-align:middle;" border="0" />'
        )

    fallback_letter = (alt_text[:1] if alt_text else "?").upper()
    return (
        f'<span role="img" aria-label="{safe_alt_text}" '
        f"style=\"display:inline-block;width:{size}px;height:{size}px;border-radius:50%;"
        "background:#041e42;color:#ffffff;font-family:'Red Hat Text', Arial, sans-serif;"
        f"font-size:{max(11, int(size*0.55))}px;line-height:{size}px;text-align:center;font-weight:700;\">"
        f"{fallback_letter}</span>"
    )


def escape_html(value: object) -> str:
    return html.escape(str(value or ""), quote=True)


def format_copy_html(value: str) -> str:
    escaped = escape_html(value)
    return escaped.replace("\n", "<br />")


# Words that mark an opponent-cell fragment as a meet, round, or tournament rather than a school.
_OCCASION_PATTERN = re.compile(
    r"\b(chsaa|state|playoffs?|regionals?|district|league|tournament|invitational|classic|qualifier|"
    r"championships?|finals?|semifinals?|quarterfinals?|round|meet|jamboree|showcase|scrimmage|scramble|relays)\b",
    re.IGNORECASE,
)
_POSTSEASON_PATTERN = re.compile(
    r"\b(state|playoffs?|regionals?|championships?|finals?|semifinals?|quarterfinals?|round)\b",
    re.IGNORECASE,
)
_CLOCK_PATTERN = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\.?$", re.IGNORECASE)
_TIME_RANGE_SPLIT = re.compile(r"\s*(?:-|–|—|\bto\b)\s*", re.IGNORECASE)
_SECOND_VARSITY_PATTERN = re.compile(r"\bvarsity\s*(?:2|ii|b)\b", re.IGNORECASE)


def split_team_name(team: str) -> tuple[str, str]:
    """Split 'Girls' Soccer - Varsity' into ('Girls' Soccer', 'Varsity')."""
    parts = re.split(r"\s+[-–—]\s+", str(team or "").strip(), maxsplit=1)
    if len(parts) == 2 and parts[0] and parts[1]:
        return parts[0], parts[1]
    return str(team or "").strip(), ""


def split_matchup(opponent: str) -> tuple[str, str]:
    """Split an athletics opponent cell into (opponent, occasion).

    The athletics site packs playoff rounds and tournaments into the opponent column,
    e.g. 'Cherry Creek H.S.,CHSAA State Semifinals' or 'League Tournament #3'.
    """
    cleaned = re.sub(r"^(vs\.?|@)\s+", "", str(opponent or "").strip(), flags=re.IGNORECASE)
    names: list[str] = []
    occasions: list[str] = []
    for part in (piece.strip() for piece in cleaned.split(",")):
        if not part:
            continue
        (occasions if _OCCASION_PATTERN.search(part) else names).append(part)
    return " / ".join(names), ", ".join(occasions)


def is_postseason(text: str) -> bool:
    return bool(_POSTSEASON_PATTERN.search(str(text or "")))


def _format_clock(text: str) -> str:
    match = _CLOCK_PATTERN.match(text.strip())
    if not match:
        return ""
    hour, minute, meridiem = match.groups()
    return f"{int(hour)}:{minute or '00'} {meridiem.upper()}M"


def format_event_time(value: str) -> str:
    """Normalize scraped times: '5:45PM' -> '5:45 PM', 'TBD' -> 'TBA', '4:00PM-6:00PM' -> '4:00 PM–6:00 PM'."""
    text = str(value or "").strip()
    if not text or text.upper() in {"TBD", "TBA"}:
        return "TBA"
    pieces = [piece for piece in _TIME_RANGE_SPLIT.split(text) if piece]
    if len(pieces) == 2 and _format_clock(pieces[0]) and _format_clock(pieces[1]):
        return f"{_format_clock(pieces[0])}–{_format_clock(pieces[1])}"
    return _format_clock(text) or text


def event_time_sort_key(value: str) -> int:
    """Minutes after midnight of the start time; all-day events first, unknown times last."""
    text = format_event_time(value).split("–")[0]
    if text.lower() == "all day":
        return -1
    match = _CLOCK_PATTERN.match(text)
    if not match:
        return 24 * 60 + 1
    hour, minute, meridiem = match.groups()
    hour_24 = int(hour) % 12 + (12 if meridiem.lower() == "p" else 0)
    return hour_24 * 60 + int(minute or 0)


class Game:
    def __init__(self, team: str, opponent: str, date: str, time: str, location: str,
                 is_home: bool, sport: str, description: str = "", link: str = "", icon: str = "",
                 drive_minutes: int | None = None):
        self.team = team
        self.opponent = opponent
        self.date = date
        self.time = time
        self.location = location
        self.is_home = is_home
        self.sport = sport.lower()
        self.description = description
        self.link = link
        self.icon = icon
        self.drive_minutes = drive_minutes
        self.event_type = 'game'  # To distinguish from arts events

    def get_sport_config(self) -> Dict[str, str]:
        """Get icon and color for the sport"""
        for sport_key, config in SPORT_CONFIG.items():
            if sport_key in self.sport:
                resolved = dict(config)
                if self.icon:
                    resolved['icon'] = self.icon
                return resolved
        # Default fallback
        resolved = dict(DEFAULT_SPORT_CONFIG)
        if self.icon:
            resolved['icon'] = self.icon
        return resolved

    def get_home_away_style(self) -> Dict[str, str]:
        """Get styling for home/away badge"""
        if self.is_home:
            return {
                'background': '#dcfce7',
                'color': '#166534',
                'text': 'Home'
            }
        else:
            return {
                'background': '#fef3c7',
                'color': '#92400e',
                'text': 'Away'
            }

class Event:
    """Class for arts and performance events"""
    def __init__(self, title: str, date: str, time: str, location: str, category: str, description: str = "", link: str = "", icon: str = ""):
        self.title = title
        self.date = date
        self.time = time
        self.location = location
        self.category = category.lower()
        self.description = description
        self.link = link
        self.icon = icon
        self.event_type = 'arts'  # To distinguish from games
        # For compatibility with game functions
        self.team = title
        self.is_home = True  # Arts events are always "home"
        self.sport = category.lower()

    def get_sport_config(self) -> Dict[str, str]:
        """Get icon and color for the arts event category"""
        for category_key, config in ARTS_CONFIG.items():
            if category_key in self.category:
                resolved = dict(config)
                if self.icon:
                    resolved['icon'] = self.icon
                return resolved
        for category_key, config in SCHOOL_EVENT_CONFIG.items():
            if category_key in self.category:
                resolved = dict(config)
                if self.icon:
                    resolved['icon'] = self.icon
                return resolved
        # Default fallback for arts and school events
        resolved = dict(DEFAULT_ARTS_CONFIG if self.event_type == 'arts' else DEFAULT_SCHOOL_EVENT_CONFIG)
        if self.icon:
            resolved['icon'] = self.icon
        return resolved

    def get_home_away_style(self) -> Dict[str, str]:
        """Get styling for event badge (always 'Event')"""
        return {
            'background': '#e0e7ff',
            'color': '#3730a3',
            'text': 'Event'
        }

ATHLETICS_ARTICLE_ID_PATTERN = re.compile(r'^fsArticle_\d+_(?P<occur_id>\d+)$')


def parse_finalsite_datetime(value: object) -> Optional[datetime]:
    """Parse a Finalsite `<time datetime="2026-11-02T17:45:00-07:00">` attribute."""
    try:
        return datetime.fromisoformat(str(value or '').strip())
    except ValueError:
        return None


def parse_athletics_date_text(date_str: str):
    """Parse the visible date text, e.g. "Sep222025", "Oct32025" or "Mar 17 2026"."""
    date_str = date_str.strip()
    # Fix date format - handle cases like "Sep222025" -> "Sep 22 2025" or "Oct32025" -> "Oct 3 2025"
    if len(date_str) >= 8 and date_str[3:].isdigit():
        month = date_str[:3]
        rest = date_str[3:]
        if len(rest) == 6:  # DDYYYY (like "222025")
            date_str = f"{month} {rest[:2]} {rest[2:]}"
        elif len(rest) == 5:  # DYYYY (like "32025")
            date_str = f"{month} {rest[:1]} {rest[1:]}"
        elif len(rest) == 7:  # DDDYYYY (like "1032025" - this shouldn't happen but just in case)
            date_str = f"{month} {rest[:2]} {rest[2:]}"

    for fmt in ('%b %d %Y', '%b%d%Y'):
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue
    return None


def athletics_display_date(value) -> str:
    """Format a date the way the scraper always has: "Nov 2 2026" (no zero padding)."""
    return f"{value.strftime('%b')} {value.day} {value.year}"


def parse_athletics_date_range(cell) -> tuple:
    """Return (start_date, end_date) for a date cell; end equals start for single-day rows."""
    stamps = [
        parsed
        for parsed in (parse_finalsite_datetime(tag.get('datetime')) for tag in cell.find_all('time'))
        if parsed is not None
    ]
    if stamps:
        start = stamps[0].date()
        return start, max(stamps[-1].date(), start)

    # Older markup only has text, with ranges like "Oct202025-Oct212025".
    date_str = cell.get_text(strip=True)
    parts = date_str.split('-') if '-' in date_str and len(date_str) > 15 else [date_str]
    start = parse_athletics_date_text(parts[0])
    end = parse_athletics_date_text(parts[-1]) if len(parts) > 1 else None
    if start is None:
        return None, None
    return start, end if end and end >= start else start


def parse_athletics_time_text(cell) -> str:
    """Prefer the machine-readable start time ("5:45 PM"); fall back to text such as "TBD"."""
    labels = [
        parsed.strftime('%I:%M %p').lstrip('0')
        for parsed in (parse_finalsite_datetime(tag.get('datetime')) for tag in cell.find_all('time'))
        if parsed is not None
    ]
    if labels:
        return ' - '.join(dict.fromkeys(labels))
    return cell.get_text(strip=True)


def parse_athletics_opponent_text(cell) -> str:
    """Comma-join opponent names ("Cherry Creek H.S.,CHSAA State Semifinals") like the text cell did."""
    names = [span.get_text(strip=True) for span in cell.find_all('span', class_='fsAthleticsOpponentName')]
    names = [name for name in names if name]
    if names:
        return ','.join(names)
    return cell.get_text(strip=True).replace('vs.', '').strip()


def attach_athletics_source_fields(game: Game, row, *, end_date) -> Game:
    """Attach the row's stable Finalsite occurrence ID, end date, and status cell to a Game."""
    detail_link = row.find('a', class_='fsAthleticsEventDetailLink')
    occur_id = str(detail_link.get('data-occurid') or '').strip() if detail_link else ''
    if not occur_id:
        title_cell = row.find('td', class_='fsTitle')
        match = ATHLETICS_ARTICLE_ID_PATTERN.match(str(title_cell.get('id') or '')) if title_cell else None
        occur_id = match.group('occur_id') if match else ''
    status_cell = row.find('td', class_='fsAthleticsStatus')

    game.source_id = f"athletics:{occur_id}" if occur_id else ""
    game.end_date = athletics_display_date(end_date) if end_date else game.date
    game.source_status = status_cell.get_text(' ', strip=True) if status_cell else ""
    game.source_metadata = {
        'occurrence_id': occur_id,
        'athletics_event_id': str(detail_link.get('data-athid') or '').strip() if detail_link else '',
    }
    return game


def parse_games_from_soup(soup: BeautifulSoup, start_date: str, end_date: str) -> tuple[List[Game], Optional[date]]:
    """
    Parse games from BeautifulSoup object
    Returns: (list of games, latest game date found)
    """
    games = []
    latest_date = None

    # Find the games table
    games_table = soup.select_one(ATHLETICS_TABLE_SELECTOR) or soup.find('table')
    if not games_table:
        print("Warning: Could not find games table on the website")
        return [], None

    start_dt = datetime.strptime(start_date, '%Y-%m-%d').date()
    end_dt = datetime.strptime(end_date, '%Y-%m-%d').date()

    # Parse each game row. Full-page responses include a header row; load-more fragments do not.
    rows = games_table.find_all('tr')

    for row in rows:
        if row.find_all('th'):
            continue

        cells = row.find_all('td')
        if len(cells) < 6:
            continue

        try:
            team = cells[0].get_text(strip=True)
            opponent = parse_athletics_opponent_text(cells[1])
            game_date, game_end_date = parse_athletics_date_range(cells[2])
            time_str = parse_athletics_time_text(cells[3])
            location = cells[4].get_text(strip=True)
            advantage = cells[5].get_text(strip=True)

            if game_date is None:
                print(f"Could not parse date: {cells[2].get_text(strip=True)}")
                continue

            # Track the latest date we've seen
            if latest_date is None or game_date > latest_date:
                latest_date = game_date

            if start_dt <= game_date <= end_dt:
                # Determine sport from team name
                sport = extract_sport_from_team(team)
                is_home = advantage.lower() == 'home'

                game = Game(
                    team=team,
                    opponent=opponent,
                    date=athletics_display_date(game_date),
                    time=time_str,
                    location=location,
                    is_home=is_home,
                    sport=sport
                )
                games.append(attach_athletics_source_fields(game, row, end_date=game_end_date))

        except Exception as e:
            print(f"Error parsing game row: {e}")
            continue

    return games, latest_date


def build_kent_denver_headers() -> Dict[str, str]:
    """Return shared request headers for Kent Denver source fetches."""
    return {'User-Agent': ATHLETICS_USER_AGENT}


def game_identity(game: Game) -> tuple:
    """Dedupe by the Finalsite occurrence ID when the row had one."""
    source_id = getattr(game, 'source_id', '')
    if source_id:
        return ('source_id', source_id)
    return (game.team, game.opponent, game.date, game.time, game.location, game.is_home, game.sport)


def extend_unique_games(existing_games: List[Game], new_games: List[Game]) -> List[Game]:
    """Append only games we have not already collected."""
    seen = {game_identity(game) for game in existing_games}

    for game in new_games:
        key = game_identity(game)
        if key in seen:
            continue
        existing_games.append(game)
        seen.add(key)

    return existing_games


def extract_load_more_context(soup: BeautifulSoup, page_html: str) -> Optional[Dict[str, str]]:
    """Extract the Finalsite load-more coordinates from the athletics table."""
    games_table = soup.select_one(ATHLETICS_TABLE_SELECTOR) or soup.find('table')
    athletics_element = games_table.find_parent('div', class_='fsAthleticsEvent') if games_table else None
    load_more_button = athletics_element.find('button', class_='fsLoadMoreButton') if athletics_element else None
    page_id_match = ATHLETICS_PAGE_ID_PATTERN.search(page_html)

    if not athletics_element or not load_more_button or not page_id_match:
        return None

    element_id = athletics_element.get('id', '').removeprefix('fsEl_')
    start_row = load_more_button.get('data-start-row')
    if not element_id or not start_row:
        return None

    return {
        'page_id': page_id_match.group('page_id'),
        'element_id': element_id,
        'start_row': start_row,
    }


class AthleticsScheduleFetchError(RuntimeError):
    pass


def scrape_athletics_schedule_with_load_more(
    start_date: str,
    end_date: str,
    *,
    initial_soup: Optional[BeautifulSoup] = None,
    initial_page_html: Optional[str] = None,
    seed_games: Optional[List[Game]] = None,
    seed_latest_date: Optional[date] = None,
    page_url: str = ATHLETICS_SCHEDULE_URL,
    widget_context: Optional[Dict[str, str]] = None,
) -> List[Game]:
    """Read an athletics table and use Finalsite's load-more endpoint when needed."""
    headers = build_kent_denver_headers()
    collected_games = list(seed_games or [])
    latest_date = seed_latest_date
    stage = f"opening {page_url}"

    try:
        end_dt = date.fromisoformat(end_date)
        context = widget_context
        if context is None:
            if initial_soup is None or initial_page_html is None:
                response = requests.get(page_url, headers=headers, timeout=30)
                response.raise_for_status()
                initial_page_html = response.text
                initial_soup = BeautifulSoup(response.content, 'html.parser')
                if page_url == ATHLETICS_CALENDAR_URL and not initial_soup.select_one(ATHLETICS_TABLE_SELECTOR):
                    raise AthleticsScheduleFetchError(f"No athletics table found on {page_url}")
                initial_games, latest_date = parse_games_from_soup(initial_soup, start_date, end_date)
                collected_games = extend_unique_games(collected_games, initial_games)

            # The next page can contain more games on the last date shown.
            if latest_date and latest_date > end_dt:
                return collected_games

            context = extract_load_more_context(initial_soup, initial_page_html)
            if not context:
                return collected_games

        next_start_row = context['start_row']
        requested_rows = set()
        stage = f"loading athletics rows from the Finalsite widget for {page_url}"

        while next_start_row:
            if next_start_row in requested_rows or len(requested_rows) >= 50:
                raise AthleticsScheduleFetchError(f"Athletics pagination did not finish for {page_url}")
            requested_rows.add(next_start_row)
            response = requests.get(
                ATHLETICS_LOAD_MORE_URL.format(element_id=context['element_id']),
                headers=headers,
                params={
                    'is_load_more': 'true',
                    'page_id': context['page_id'],
                    'parent_id': context['element_id'],
                    'start_row': next_start_row,
                },
                timeout=30,
            )
            response.raise_for_status()

            fragment_soup = BeautifulSoup(response.content, 'html.parser')
            if not fragment_soup.find('table'):
                raise AthleticsScheduleFetchError(f"No athletics table found while {stage}")
            page_games, page_latest_date = parse_games_from_soup(fragment_soup, start_date, end_date)
            collected_games = extend_unique_games(collected_games, page_games)

            if page_latest_date and (latest_date is None or page_latest_date > latest_date):
                latest_date = page_latest_date

            if latest_date and latest_date > end_dt:
                break

            next_button = fragment_soup.find('button', class_='fsLoadMoreButton')
            next_start_row = next_button.get('data-start-row') if next_button else None

        return collected_games

    except requests.RequestException as e:
        upstream = e.response
        if upstream is not None and (ray_id := upstream.headers.get('cf-ray')):
            mitigation = upstream.headers.get('cf-mitigated', '')
            print(
                f"Athletics Cloudflare response: HTTP {upstream.status_code} "
                f"cf-ray={ray_id!r} cf-mitigated={mitigation!r} url={upstream.url!r}"
            )
        raise AthleticsScheduleFetchError(f"Athletics schedule fetch failed while {stage}: {e}") from e


def scrape_athletics_schedule_with_selenium(start_date: str, end_date: str) -> List[Game]:
    """Legacy compatibility wrapper for the former Selenium-based Stage 2 fetch."""
    return scrape_athletics_schedule_with_load_more(start_date, end_date)


def scrape_athletics_schedule(start_date: str, end_date: str) -> List[Game]:
    """Try the public schedule and calendar views of the same athletics events."""
    attempts = (
        ("Athletics schedule", {}),
        ("Athletics widget", {"widget_context": ATHLETICS_SCHEDULE_WIDGET}),
        ("School calendar fallback", {"page_url": ATHLETICS_CALENDAR_URL}),
    )
    failures = []
    for source, options in attempts:
        try:
            return scrape_athletics_schedule_with_load_more(start_date, end_date, **options)
        except AthleticsScheduleFetchError as error:
            message = f"{source} failed: {error}"
            print(message)
            failures.append(message)
    raise AthleticsScheduleFetchError("; ".join(failures))

def extract_sport_from_team(team_name: str) -> str:
    """Extract sport name from team name"""
    team_lower = team_name.lower()

    for sport in SPORT_CONFIG.keys():
        if sport in team_lower:
            return sport

    # Additional mappings for common variations
    if 'xc' in team_lower or 'cross country' in team_lower:
        return 'cross country'
    elif 'track' in team_lower:
        return 'track'

    return 'other'

def extract_arts_category(event_title: str) -> str:
    """Extract arts category from event title"""
    title_lower = event_title.lower()

    # Check for specific categories
    for category in ARTS_CONFIG.keys():
        if category in title_lower:
            return category

    # Default to 'performance' if no specific category found
    return 'performance'


def ical_source_id(component) -> str:
    """Stable arts ID from the VEVENT UID (plus RECURRENCE-ID for overridden instances)."""
    uid = str(component.get('uid') or '').strip()
    if not uid:
        return ''
    recurrence = component.get('recurrence-id')
    recurrence_value = getattr(recurrence, 'dt', None)
    return f"arts:{uid}#{recurrence_value.isoformat()}" if recurrence_value is not None else f"arts:{uid}"


def ical_end_date(component, start_value, *, timezone=None):
    """Last calendar day an iCal event covers. DTEND is exclusive for all-day events."""
    start_day = start_value.date() if isinstance(start_value, datetime) else start_value
    end_value = getattr(component.get('dtend'), 'dt', None)
    if end_value is None:
        return start_day
    if isinstance(end_value, datetime):
        if timezone is not None and end_value.tzinfo is not None:
            end_value = end_value.astimezone(timezone)
        end_day = end_value.date()
        if end_value.time() == datetime.min.time() and end_day > start_day:
            end_day -= timedelta(days=1)  # ends at midnight, so the previous day is the last one
    else:
        end_day = end_value - timedelta(days=1)
    return max(end_day, start_day)


def fetch_arts_events(start_date: str, end_date: str) -> List[Event]:
    """
    Fetch arts events from Kent Denver iCal feed for the specified date range
    """
    ical_url = "https://www.kentdenver.org/cf_calendar/feed.cfm?type=ical&feedID=8017725D73BE4200B7C10FDFFBB83FAF"

    try:
        headers = build_kent_denver_headers()
        response = requests.get(ical_url, headers=headers, timeout=30)
        response.raise_for_status()

        # Parse iCal data
        cal = Calendar.from_ical(response.content)
        events = []

        start_dt = datetime.strptime(start_date, '%Y-%m-%d').date()
        end_dt = datetime.strptime(end_date, '%Y-%m-%d').date()
        denver = ZoneInfo(SIGNAGE_TIMEZONE)

        for component in cal.walk():
            if component.name != "VEVENT":
                continue
            try:
                event_dt = getattr(component.get('dtstart'), 'dt', None)
                if not isinstance(event_dt, date):
                    raise ValueError("event start is missing or invalid")
                if isinstance(event_dt, datetime):
                    if event_dt.tzinfo is not None:
                        event_dt = event_dt.astimezone(denver)
                    event_date = event_dt.date()
                    event_time = event_dt.strftime('%I:%M %p').lstrip('0')
                else:
                    event_date = event_dt
                    event_time = 'All Day'
                if not start_dt <= event_date <= end_dt:
                    continue

                summary = str(component.get('summary', 'Untitled Event'))
                event = Event(
                    title=summary,
                    date=event_date.strftime('%b %d %Y'),
                    time=event_time,
                    location=str(component.get('location', 'TBA')),
                    category=extract_arts_category(summary),
                )
                event.source_id = ical_source_id(component)
                event.end_date = ical_end_date(component, event_dt, timezone=denver).strftime('%b %d %Y')
                events.append(event)
            except (KeyError, TypeError, ValueError) as error:
                raise RuntimeError(f"Arts calendar event could not be parsed: {error}") from error

        return events

    except requests.RequestException as e:
        raise RuntimeError(f"Arts calendar fetch failed: {e}") from e

def format_date_range(start_date: str, end_date: str) -> str:
    """Format date range for display (e.g., 'September 22–27, 2025')"""
    start_dt = datetime.strptime(start_date, '%Y-%m-%d')
    end_dt = datetime.strptime(end_date, '%Y-%m-%d')
    
    if start_dt.month == end_dt.month and start_dt.year == end_dt.year:
        return f"{start_dt.strftime('%B')} {start_dt.day}–{end_dt.day}, {start_dt.year}"
    elif start_dt.year == end_dt.year:
        return f"{start_dt.strftime('%B %d')}–{end_dt.strftime('%B %d')}, {start_dt.year}"
    else:
        return f"{start_dt.strftime('%B %d, %Y')}–{end_dt.strftime('%B %d, %Y')}"

def group_games_by_date(games: List[Union[Game, Event]]) -> Dict[str, List[Union[Game, Event]]]:
    """Group games and events by date"""
    games_by_date = {}

    for game in games:
        # The athletics site writes "Nov 7 2026" and the arts feed "Nov 07 2026"; key both the same way.
        try:
            date_key = datetime.strptime(game.date, '%b %d %Y').strftime('%b %d %Y')
        except ValueError:
            date_key = game.date
        if date_key not in games_by_date:
            games_by_date[date_key] = []
        games_by_date[date_key].append(game)

    return games_by_date


def is_middle_school_game(team_name: str) -> bool:
    """Determine if a game is for middle school based on team name"""
    team_lower = team_name.lower()

    # Check for explicit middle school indicators
    middle_school_indicators = [
        'middle school', 'ms', '6th', '7th', '8th',
        'sixth', 'seventh', 'eighth'
    ]

    return any(indicator in team_lower for indicator in middle_school_indicators)

def separate_games_by_school(games: List[Game]) -> tuple[List[Game], List[Game]]:
    """Separate games into middle school and upper school lists"""
    middle_school_games = []
    upper_school_games = []

    for game in games:
        if is_middle_school_game(game.team):
            middle_school_games.append(game)
        else:
            upper_school_games.append(game)

    return middle_school_games, upper_school_games

def get_current_week():
    """Get the Monday and Sunday of the current week"""
    today = datetime.now()

    # Find Monday of current week
    days_since_monday = today.weekday()
    monday = today - timedelta(days=days_since_monday)

    # Find Sunday of current week
    sunday = monday + timedelta(days=6)

    return monday.strftime('%Y-%m-%d'), sunday.strftime('%Y-%m-%d')

def get_next_week():
    """Get the Monday and Sunday of next week"""
    today = datetime.now()

    # Find Monday of current week
    days_since_monday = today.weekday()
    current_monday = today - timedelta(days=days_since_monday)

    # Find Monday of next week
    next_monday = current_monday + timedelta(days=7)

    # Find Sunday of next week
    next_sunday = next_monday + timedelta(days=6)

    return next_monday.strftime('%Y-%m-%d'), next_sunday.strftime('%Y-%m-%d')

def is_varsity_game(team_name: str) -> bool:
    """Determine if a game is varsity level based on team name"""
    team_lower = team_name.lower()

    if 'junior varsity' in team_lower:
        return False
    if any(indicator in team_lower for indicator in ('varsity', 'var')):
        return True
    non_varsity_indicators = ('jv', 'c team', '6th', '7th', '8th', 'middle school', 'ms')
    if any(indicator in team_lower for indicator in non_varsity_indicators):
        return False

    # Upper-school teams without a level use the varsity schedule.
    return not is_middle_school_game(team_name)

def get_missing_weekdays(games_by_date: Dict[str, List[Game]], start_date: str, end_date: str) -> List[str]:
    """Find weekdays (Mon-Fri) that have no games but are between days that do have games"""
    # Convert game dates to datetime objects
    game_dates = []
    for date_str in games_by_date.keys():
        try:
            game_date = datetime.strptime(date_str, '%b %d %Y')
            game_dates.append(game_date)
        except ValueError:
            continue

    if len(game_dates) < 2:
        return []  # Need at least 2 game days to find missing days between them

    game_dates.sort()
    start_dt = datetime.strptime(start_date, '%Y-%m-%d')
    end_dt = datetime.strptime(end_date, '%Y-%m-%d')

    missing_weekdays = []

    # Check each day in the range
    current_date = start_dt
    while current_date <= end_dt:
        # Only check weekdays (Monday=0 to Friday=4)
        if current_date.weekday() < 5:
            # Check if this date has games
            date_str = current_date.strftime('%b %d %Y')
            if date_str not in games_by_date:
                # Check if this date is between game days (not at the very beginning or end)
                is_between_games = False
                for i in range(len(game_dates) - 1):
                    if game_dates[i] < current_date < game_dates[i + 1]:
                        is_between_games = True
                        break

                if is_between_games:
                    missing_weekdays.append(date_str)

        current_date += timedelta(days=1)

    return missing_weekdays

def main():
    from .athletics_ical import fetch_athletics_calendars
    parser = argparse.ArgumentParser(
        description='Generate Kent Denver weekly games emails',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  %(prog)s                                    # Generate emails for next week in folder (e.g., oct06/)
  %(prog)s --this-week                        # Generate emails for current week in folder (e.g., sep29/)
  %(prog)s --next-week                        # Generate emails for next week (explicit)
  %(prog)s --start-date 2025-09-22 --end-date 2025-09-27
                                              # Generate emails for custom date range in folder (e.g., sep22/)
        '''
    )

    # Date range options (mutually exclusive)
    date_group = parser.add_mutually_exclusive_group()
    date_group.add_argument('--this-week', action='store_true',
                           help='Generate emails for current week (Monday-Sunday)')
    date_group.add_argument('--next-week', action='store_true',
                           help='Generate emails for next week (Monday-Sunday)')
    date_group.add_argument('--start-date',
                           help='Custom start date (YYYY-MM-DD). Requires --end-date')

    parser.add_argument('--end-date',
                       help='Custom end date (YYYY-MM-DD). Requires --start-date')
    parser.add_argument('--output-dir',
                       help='Output directory for generated files (defaults to auto-generated week folder)')
    parser.add_argument('--output-ms',
                       help='Middle school output filename with path (auto-generated in output directory if not specified)')
    parser.add_argument('--output-us',
                       help='Upper school output filename with path (auto-generated in output directory if not specified)')
    parser.add_argument('--firestore-draft', action='store_true',
                       help='Publish the scraped week to Firestore as the draft source of truth')
    parser.add_argument('--skip-html', action='store_true',
                       help='Skip HTML generation (useful for Firestore-only automation runs)')

    args = parser.parse_args()

    if args.skip_html and not args.firestore_draft:
        parser.error("--skip-html requires --firestore-draft")

    # Determine date range
    if args.start_date and args.end_date:
        start_date, end_date = args.start_date, args.end_date
        date_source = "custom range"
    elif args.start_date or args.end_date:
        parser.error("--start-date and --end-date must be used together")
    elif args.this_week:
        start_date, end_date = get_current_week()
        date_source = "current week"
    elif args.next_week:
        start_date, end_date = get_next_week()
        date_source = "next week"
    else:
        # Default to next week if no options specified
        start_date, end_date = get_next_week()
        date_source = "next week (default)"

    # Generate folder name and default filenames if not specified
    monday_date = datetime.strptime(start_date, '%Y-%m-%d')
    date_str = monday_date.strftime('%b%d').lower()

    folder_name = None
    if not args.skip_html:
        # Determine output directory
        if args.output_dir:
            folder_name = args.output_dir
        else:
            folder_name = date_str

        if not args.output_ms:
            args.output_ms = os.path.join(folder_name, f'games-week-middle-school-{date_str}.html')
        if not args.output_us:
            args.output_us = os.path.join(folder_name, f'games-week-upper-school-{date_str}.html')

    print(f"🏈 Generating events emails for {date_source}: {start_date} to {end_date}")

    print("🔍 Reading Kent Denver athletics team calendars...")
    games = fetch_athletics_calendars(start_date, end_date)
    print(f"✅ Found {len(games)} sports games")

    print("🎭 Fetching arts events from Kent Denver calendar...")
    arts_events = fetch_arts_events(start_date, end_date)
    print(f"✅ Found {len(arts_events)} arts events")

    # Combine games and arts events
    all_events = games + arts_events

    if not all_events:
        print("❌ No games or events found for the specified date range.")
        print("   Please check:")
        print("   - Date range is correct")
        print("   - Kent Denver websites are accessible")
        print("   - Events are published on the websites")
        sys.exit(1)

    print(f"✅ Total: {len(all_events)} events (games + arts)")

    # Separate events by school level
    printable_events = [event for event in all_events if not athletics_status(getattr(event, "source_status", ""))]
    middle_school_events, upper_school_events = separate_games_by_school(printable_events)

    print(f"📚 Middle School: {len(middle_school_events)} events")
    print(f"🎓 Upper School: {len(upper_school_events)} events")

    # Generate date range string
    date_range = format_date_range(start_date, end_date)

    source_summary = {
        'sportsGames': len(games),
        'artsEvents': len(arts_events),
        'totalEvents': len(all_events),
        'middleSchoolEvents': len(middle_school_events),
        'upperSchoolEvents': len(upper_school_events),
    }

    if args.firestore_draft:
        firestore_publish_config = FirestoreDraftPublishConfig.from_env()
        missing_firestore = firestore_publish_config.missing()

        if missing_firestore:
            print(f"❌ Missing Firestore configuration: {', '.join(missing_firestore)}")
            print("   Provide these environment variables before using --firestore-draft.")
            sys.exit(1)

        print("🔥 Publishing Firestore draft week...")
        draft_document = build_week_draft_document(
            start_date=start_date,
            end_date=end_date,
            events=all_events,
            summary=source_summary,
            run_context=firestore_publish_config.run_context(),
            is_middle_school_game=is_middle_school_game,
            is_varsity_game=is_varsity_game,
        )
        document_path = create_week_draft(
            document=draft_document,
            access_token=firestore_publish_config.access_token,
            project_id=firestore_publish_config.project_id,
            database_id=firestore_publish_config.database_id,
            collection=firestore_publish_config.collection_name,
        )
        print(f"✅ Firestore draft created: {document_path}")
        print(f"🔥 Draft ready for review: {draft_document['weekKey']}")
        print(f"DRAFT_WEEK_KEY={draft_document['weekKey']}")
        print(f"DRAFT_DOCUMENT_PATH={document_path}")
        print("DRAFT_REVIEW_STATUS=ready")

    if not args.skip_html:
        created_output_dirs: set[str] = set()

        def ensure_parent_dir(path: str) -> None:
            parent_dir = os.path.dirname(path) or "."
            if parent_dir in created_output_dirs or os.path.exists(parent_dir):
                return
            os.makedirs(parent_dir, exist_ok=True)
            created_output_dirs.add(parent_dir)
            print(f"Created folder: {parent_dir}")

        # Generate Middle School email
        if middle_school_events:
            ms_events_by_date = group_games_by_date(middle_school_events)
            ms_categories = set(event.sport for event in middle_school_events)
            ms_categories_list = ', '.join(cat.title() for cat in sorted(ms_categories))

            print(f"📝 Generating Middle School email for {len(ms_events_by_date)} days with {len(ms_categories)} categories...")
            ms_html_content = generate_html_email(ms_events_by_date, date_range, ms_categories_list,
                                                start_date, end_date, "Middle School")

            ensure_parent_dir(args.output_ms)
            with open(args.output_ms, 'w', encoding='utf-8') as f:
                f.write(ms_html_content)

            print(f"✅ Middle School email generated: {args.output_ms}")
        else:
            print("⚠️  No Middle School events found")

        # Generate Upper School email
        if upper_school_events:
            us_events_by_date = group_games_by_date(upper_school_events)
            us_categories = set(event.sport for event in upper_school_events)
            us_categories_list = ', '.join(cat.title() for cat in sorted(us_categories))

            print(f"📝 Generating Upper School email for {len(us_events_by_date)} days with {len(us_categories)} categories...")
            us_html_content = generate_html_email(us_events_by_date, date_range, us_categories_list,
                                                start_date, end_date, "Upper School")

            ensure_parent_dir(args.output_us)
            with open(args.output_us, 'w', encoding='utf-8') as f:
                f.write(us_html_content)

            print(f"✅ Upper School email generated: {args.output_us}")
        else:
            print("⚠️  No Upper School events found")

        print(f"\n🎉 Email generation complete! Files saved in: {folder_name}/")
        print("📧 Ready to send professional emails with sports games and arts events!")
    elif args.firestore_draft:
        print("\n🎉 Draft ingest complete! Firestore now holds the review draft for this week.")


# ---------------------------------------------------------------------------
# Weekly email rendering
#
# Laid out like an athletic department's pocket schedule card: two inks (KDS navy, with
# KDS red only for home games), ruled rows, and each day's date as a big numeral.
# Tables and inline styles throughout so Gmail, Apple Mail, and Outlook agree; the
# brand fonts load where the client allows and fall back to Georgia/Times/Arial.
# ---------------------------------------------------------------------------

EMAIL_INK = "#041e42"
EMAIL_INK_SOFT = "#3d4f6e"
EMAIL_INK_MUTED = "#5a6a85"
EMAIL_RULE = "#d5dbe4"
EMAIL_RED = "#a11919"
EMAIL_GROUND = "#eceff3"
EMAIL_SANS = "'Red Hat Text','Helvetica Neue',Helvetica,Arial,sans-serif"
EMAIL_SERIF = "'Crimson Pro',Georgia,'Times New Roman',serif"
# Georgia's figures are old-style; Times keeps the date numerals lining when Crimson Pro can't load.
EMAIL_NUMERALS = "'Crimson Pro','Times New Roman',Times,serif"
EMAIL_DEFAULT_HEADING = "This Week at Kent Denver"
EMAIL_HIGHLIGHTS_LABEL = "Worth the trip"
EMAIL_SCHEDULE_LABEL = "Full schedule"
EMAIL_EMPTY_DAY_TEMPLATE = "No events on {weekday}."

_EMAIL_HEADING_STYLE = f"margin:0;font-family:{EMAIL_SERIF};font-size:22px;line-height:27px;font-weight:600;color:{EMAIL_INK};"


def is_performance(item: Union[Game, Event]) -> bool:
    if getattr(item, 'event_type', '') == 'game':
        return False
    category = str(getattr(item, 'category', '') or '').lower()
    return any(key in category for key in ARTS_CONFIG)


def _email_marker_color(item: Union[Game, Event]) -> str:
    if getattr(item, 'event_type', '') != 'game':
        return EMAIL_ARTS_MARKER_COLOR if is_performance(item) else EMAIL_DEFAULT_MARKER_COLOR
    sport = str(getattr(item, 'sport', '') or '').lower()
    for key, color in EMAIL_MARKER_COLORS.items():
        if key in sport:
            return color
    return EMAIL_DEFAULT_MARKER_COLOR


def _known_location(location: str) -> str:
    text = str(location or '').strip()
    return '' if text.upper() in {'TBA', 'TBD'} else text


def _same_place(first: str, second: str) -> bool:
    def normalize(value: str) -> str:
        return re.sub(r'[^a-z0-9]+', ' ', value.lower()).strip()

    a, b = normalize(first), normalize(second)
    return bool(a and b) and (a in b or b in a)


def email_event_parts(item: Union[Game, Event]) -> dict[str, str]:
    """Split one event into title, level, matchup, occasion, and venue (plain text).

    Games follow schedule-card convention: 'vs. Opponent' at home or a neutral site,
    'at Opponent' when the game is on the opponent's campus (the venue is then implied).
    """
    location = _known_location(getattr(item, 'location', ''))
    if getattr(item, 'event_type', '') != 'game':
        title = str(item.title)
        category = str(getattr(item, 'category', '') or '').strip().title()
        if category.lower() in title.lower():
            category = ''
        return {'title': title, 'level': '', 'matchup': '', 'occasion': category, 'venue': location}

    program, level = split_team_name(item.team)
    opponent, occasion = split_matchup(item.opponent)
    if not item.is_home and location.lower() == 'on campus':
        location = ''  # The athletics site's "On Campus" is the host's campus, which for an away game isn't ours.
    if opponent and not item.is_home and (not location or _same_place(location, opponent)):
        matchup, venue = f"at {opponent}", ''
    else:
        matchup, venue = (f"vs. {opponent}" if opponent else ''), (location or 'Location TBA')
    return {'title': program, 'level': level, 'matchup': matchup, 'occasion': occasion, 'venue': venue}


def email_event_lines(item: Union[Game, Event]) -> tuple[str, str, str]:
    """Return (title, level, detail) for one schedule row as plain text."""
    parts = email_event_parts(item)
    detail = ' · '.join(part for part in (parts['matchup'], parts['occasion'], parts['venue']) if part)
    return parts['title'], parts['level'], detail


def _keep_together(text: str, *, limit: int = 28) -> str:
    """Escape text, binding its words with no-break spaces when it fits on one phone line.

    Lines then break only between ' · ' parts ('Kent Denver Gym', not 'Kent / Denver Gym').
    """
    escaped = escape_html(text)
    return escaped.replace(' ', '&nbsp;') if len(text) <= limit else escaped


def _email_time_html(time_text: str) -> str:
    """Timetable cell text; a range sets its end time on a second, lighter line."""
    start, _, end = time_text.partition('–')
    if not end:
        return escape_html(time_text)
    return f'{escape_html(start)}<br /><span style="font-weight:400;">to {escape_html(end)}</span>'


def _email_home_mark(item: Union[Game, Event]) -> str:
    if getattr(item, 'event_type', '') != 'game' or not item.is_home:
        return ''
    return f'&nbsp;&nbsp;<span class="h" style="color:{EMAIL_RED};font-size:11px;font-weight:700;letter-spacing:.06em;">HOME</span>'


def _email_drive_mark(item: Union[Game, Event]) -> str:
    if getattr(item, 'event_type', '') != 'game' or item.is_home or item.drive_minutes is None:
        return ''
    return (
        ' <span style="white-space:nowrap;font-size:12px;">'
        '<strong style="font-size:11px;letter-spacing:.06em;">AWAY</strong>'
        ' <span class="drive-time" style="display:inline-block;padding:1px 6px;background-color:#eaf1fb;'
        'color:#173b65;border:1px solid #a9bdd7;border-radius:4px;font-weight:700;line-height:16px;">'
        f'{drive_time_text(item.drive_minutes)}</span></span>'
    )


def _email_row_html(item: Union[Game, Event], when_html: str, *, rule_below: bool = True) -> str:
    parts = email_event_parts(item)
    rule = f"border-bottom:1px solid {EMAIL_RULE};" if rule_below else ""
    swatch = (
        '<span class="sw" style="display:inline-block;width:8px;height:8px;margin:0 7px 2px 0;'
        f'background-color:{_email_marker_color(item)};vertical-align:middle;mso-hide:all;"></span>'
    )
    home_html = _email_home_mark(item)
    # Bind the level's last two words ("7th Grade", "C Team") and the HOME mark, so a line can
    # break only ahead of them ("Volleyball MS / 7th Grade HOME"), never inside a name.
    level_words = escape_html(parts['level']).split()
    head, tail = level_words[:-2], '&nbsp;'.join(level_words[-2:])
    level_html = ''.join(f' {word}' for word in head)
    if home_html:
        level_html += f'{" " if tail else ""}<span style="white-space:nowrap;">{tail}{home_html}</span>'
    elif tail:
        level_html += f' {tail}'
    detail_html = ' · '.join(
        _keep_together(part) for part in (parts['matchup'], parts['occasion'], parts['venue']) if part
    )
    extra_html = ""
    description = str(getattr(item, 'description', '') or '').strip()
    link = str(getattr(item, 'link', '') or '').strip()
    if description:
        extra_html += (
            f'<br /><span class="i2" style="font-size:13px;line-height:19px;color:{EMAIL_INK_MUTED};">'
            f'{format_copy_html(description)}</span>'
        )
    if link:
        extra_html += (
            f'<br /><a class="i" href="{escape_html(link)}" style="color:{EMAIL_INK};font-size:13px;line-height:19px;'
            'font-weight:700;text-decoration:underline;">More details</a>'
        )
    return f'''
<tr>
<td class="r tc" width="78" valign="top" style="width:78px;padding:11px 10px 11px 0;{rule}font-size:14px;line-height:20px;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap;">{when_html}</td>
<td class="r" valign="top" style="padding:11px 0;{rule}font-size:15px;line-height:21px;">{swatch}<strong style="font-weight:600;">{escape_html(parts['title'])}</strong>{level_html}{_email_drive_mark(item)}<br /><span class="i2" style="font-size:14px;line-height:20px;color:{EMAIL_INK_SOFT};">{detail_html}</span>{extra_html}</td>
</tr>'''


def _email_highlight_html(item: Union[Game, Event], when_text: str) -> str:
    """One 'Worth the trip' entry: a single run-on line, unlike the two-line timetable row."""
    parts = email_event_parts(item)
    is_game = getattr(item, 'event_type', '') == 'game'
    level = parts['level'] if parts['level'].lower() != 'varsity' else ''
    occasion = parts['occasion'] if is_game else ''
    named = special_occasion(item)  # e.g. 'Senior Night' typed into the description, which this line omits
    if named and named.lower() not in ' '.join((parts['title'], parts['matchup'], occasion)).lower():
        occasion = ', '.join(part for part in (occasion, named.title()) if part)
    what_html = f'<strong style="font-weight:600;">{escape_html(" ".join(p for p in (parts["title"], level) if p))}</strong>'
    if parts['matchup']:
        what_html += f" {_keep_together(parts['matchup'])}"
    if occasion:
        what_html += f", {_keep_together(occasion)}"
    venue = '' if parts['venue'] == 'Location TBA' else parts['venue']
    venue_html = (
        f'<span class="i2" style="color:{EMAIL_INK_SOFT};"> · {_keep_together(venue)}</span>' if venue else ''
    )
    return f'''
<tr><td class="r" style="padding:10px 0;border-bottom:1px solid {EMAIL_RULE};font-size:15px;line-height:22px;"><span style="font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap;">{escape_html(when_text)}</span>&nbsp;&nbsp; {what_html}{venue_html}{_email_home_mark(item)}{_email_drive_mark(item)}</td></tr>'''


def _email_day_rows(items: List[Union[Game, Event]]) -> list[tuple[Union[Game, Event], list[str]]]:
    """Sort a day's events by time and fold repeat showings of one event into a single row."""
    rows: list[tuple[Union[Game, Event], list[str]]] = []
    showing_index: dict[tuple[str, str], int] = {}
    ordered = sorted(items, key=lambda item: (event_time_sort_key(item.time), str(item.team).lower()))
    for item in ordered:
        time_text = format_event_time(item.time)
        if getattr(item, 'event_type', '') != 'game':
            key = (str(item.title).strip().lower(), str(item.location).strip().lower())
            if key in showing_index:
                times = rows[showing_index[key]][1]
                if time_text not in times:
                    times.append(time_text)
                continue
            showing_index[key] = len(rows)
        rows.append((item, [time_text]))
    return rows


# "Worth the trip" scoring. Each event earns points from the rules below and the best few that
# clear EMAIL_HIGHLIGHT_MIN_SCORE make the list. Tuned on the spring 2026 through January 2027
# schedules: CHSAA rounds, hosted tournaments, Colorado Academy games, homecoming, and evening shows.
EMAIL_HIGHLIGHT_MIN_SCORE = 65
EMAIL_HIGHLIGHT_MARQUEE_SCORE = 85  # Postseason, rivalry, and evening-show territory.
EMAIL_HIGHLIGHT_LIMIT = 4
_RIVALS = ("colorado academy",)
_SPECIAL_OCCASION_PATTERN = re.compile(
    r"\b(homecoming|senior (?:night|day)|showdown|rivalry|alumni (?:night|day|game)|"
    r"(?:family|parents?) (?:night|day|weekend)|pink (?:out|game)|white ?out)\b",
    re.IGNORECASE,
)
_HOSTED_EVENT_PATTERN = re.compile(r"\b(kent denver|sun devils?|sun runner)\b", re.IGNORECASE)
_TOURNAMENT_PATTERN = re.compile(r"\b(invitational|invite|tournament|classic|memorial|meet|championships?)\b", re.IGNORECASE)
_NOT_A_CONTEST_PATTERN = re.compile(r"\b(scrimmages?|fun run)\b", re.IGNORECASE)
_SPECTATOR_SPORTS = ("football", "basketball", "soccer", "volleyball", "lacrosse", "hockey", "baseball")
_TOP_GRADE_PATTERN = re.compile(r"\b(8th|7th/8th|middle school)\b", re.IGNORECASE)


_CHSAA_ROUND_POINTS = 80  # Regionals and up; league tournaments score below this.


def _postseason_points(text: str) -> int:
    """Points for how far into the postseason a game is; 0 for the regular season."""
    lowered = text.lower()
    if 'league' in lowered:
        return 45 if re.search(r'\b(tournament|championships?)\b', lowered) else 0
    if 'semifinal' in lowered:
        return 95
    if 'quarterfinal' in lowered:
        return 90
    if 'championship' in lowered or re.search(r'\bfinals?\b', lowered):
        return 100
    if re.search(r'\bregionals?\b', lowered):
        return 80
    if 'state' in lowered or is_postseason(lowered):
        return 85
    return 0


def _show_name(title: str) -> str:
    """'Spring Music Showcase: The 303, Bassline' -> 'Spring Music Showcase'."""
    return str(title or '').split(':', 1)[0].strip()


def special_occasion(item: Union[Game, Event]) -> str:
    """A named occasion staff or the schedule attach to an event ('Senior Night', 'Homecoming'), or ''."""
    for field in ('title', 'team', 'opponent', 'description'):
        match = _SPECIAL_OCCASION_PATTERN.search(str(getattr(item, field, '') or ''))
        if match:
            return match.group(0)
    return ''


def _is_prime_time(item: Union[Game, Event]) -> bool:
    """Weekends, or a known start at 5 PM or later."""
    if datetime.strptime(item.date, '%b %d %Y').weekday() >= 5:
        return True
    return 17 * 60 <= event_time_sort_key(item.time) <= 24 * 60


def _nearby_varsity_game(item: Union[Game, Event]) -> bool:
    return (
        item.event_type == 'game' and not item.is_home
        and item.drive_minutes is not None and item.drive_minutes < NEARBY_VARSITY_MINUTES
        and is_varsity_game(item.team) and not is_middle_school_game(item.team)
        and not _SECOND_VARSITY_PATTERN.search(item.team)
    )


def highlight_score(item: Union[Game, Event], *, is_middle_school: bool, homecoming_week: bool = False) -> int:
    """How strongly one event belongs in 'Worth the trip'. 0 means never."""
    occasion_bonus = 35 if special_occasion(item) else 0
    if getattr(item, 'event_type', '') != 'game':
        title = str(item.title)
        if not is_performance(item):
            return 75 if occasion_bonus else 0  # Staff events only with a named occasion.
        if ARTS_NOTICE_PATTERN.search(title) or format_event_time(item.time).lower() == 'all day':
            return 0  # Exhibit opening/closing markers, webinars, conferences.
        if 'reception' in title.lower():
            return 70
        # Evenings and weekends are when families can come; school-day shows only fill open slots.
        return 80 if _is_prime_time(item) else 65

    team, opponent = str(item.team), str(item.opponent)
    if _NOT_A_CONTEST_PATTERN.search(opponent):
        return 0
    if not is_middle_school and (not is_varsity_game(team) or _SECOND_VARSITY_PATTERN.search(team)):
        return 0
    program = split_team_name(team)[0].lower()
    home = bool(item.is_home)
    team_sport = any(sport in f"{item.sport} {program}" for sport in _SPECTATOR_SPORTS)
    rival = any(name in opponent.lower() for name in _RIVALS)

    stage = _postseason_points(opponent)
    if stage:
        return stage + (15 if home else 0) + (10 if team_sport else 0) + (25 if rival else 0)

    _, occasion = split_matchup(opponent)
    if _HOSTED_EVENT_PATTERN.search(occasion) or (home and _TOURNAMENT_PATTERN.search(occasion)):
        score = 55  # A tournament Kent Denver hosts.
    elif occasion:
        score = 20  # Someone else's invitational or meet.
    else:
        score = 35
    score += 20 if home else 0
    score += 15 if team_sport else 0
    score += 5 if home and 'football' in program else 0
    score += 10 if _is_prime_time(item) else 0
    score += 25 if rival else 0
    is_homecoming_weekend = datetime.strptime(item.date, '%b %d %Y').weekday() >= 4
    score += 15 if homecoming_week and home and is_homecoming_weekend else 0
    score += occasion_bonus
    return max(score, EMAIL_HIGHLIGHT_MIN_SCORE) if _nearby_varsity_game(item) else score


def pick_email_highlights(
    items: List[Union[Game, Event]],
    *,
    is_middle_school: bool,
) -> list[tuple[Union[Game, Event], str]]:
    """Choose the few events worth the trip, in date order, each with a multi-day label ('' if one day).

    Every event is scored by highlight_score; repeat showings and multi-day tournaments count once.
    The list keeps one entry per team (or show) and at most two performances.
    """
    if len(items) < 5:
        items = [item for item in items if _nearby_varsity_game(item)]
        if not items:
            return []

    def day_of(item: Union[Game, Event]) -> datetime:
        return datetime.strptime(item.date, '%b %d %Y')

    def chronological(item: Union[Game, Event]) -> tuple[datetime, int]:
        return day_of(item), event_time_sort_key(item.time)

    def run_label(run: list[Union[Game, Event]]) -> str:
        days = sorted({day_of(item) for item in run})
        if len(days) == 1:
            return ''
        names = [day.strftime('%a') for day in days]
        consecutive = all((later - earlier).days == 1 for earlier, later in zip(days, days[1:]))
        return f"{names[0]}–{names[-1]}" if consecutive else ', '.join(names)

    homecoming_week = any('homecoming' in special_occasion(item).lower() for item in items)

    # Fold repeat showings of a performance, and each day of one tournament, into a single candidate.
    runs: dict[tuple[str, ...], list[Union[Game, Event]]] = {}
    for item in sorted(items, key=chronological):
        if getattr(item, 'event_type', '') == 'game':
            _, occasion = split_matchup(item.opponent)
            key = ('game', item.team, occasion.lower()) if occasion else ('game', item.team, str(id(item)))
        else:
            key = ('event', _show_name(item.title).lower())
        runs.setdefault(key, []).append(item)

    # A team's later postseason rounds this week depend on its earlier result.
    first_round: dict[str, int] = {}
    for item in sorted(items, key=chronological):
        if getattr(item, 'event_type', '') == 'game' and _postseason_points(item.opponent) >= _CHSAA_ROUND_POINTS:
            first_round.setdefault(item.team, id(item))

    candidates = []
    for key, run in runs.items():
        score = max(highlight_score(item, is_middle_school=is_middle_school, homecoming_week=homecoming_week) for item in run)
        first = run[0]
        is_game = key[0] == 'game'
        if is_game and first_round.get(first.team, id(first)) != id(first):
            score -= 45
        if not is_game and len(run) > 1:
            score += 5  # More than one chance to see it.
        if score >= EMAIL_HIGHLIGHT_MIN_SCORE:
            candidates.append((score, first, run))

    # Ties go to the postseason, then the oldest grade level, then the earlier event.
    def rank(candidate: tuple) -> tuple:
        score, first, _ = candidate
        stage = _postseason_points(str(getattr(first, 'opponent', '')))
        return -score, -stage, not _TOP_GRADE_PATTERN.search(str(first.team)), chronological(first)

    candidates.sort(key=rank)
    marquee = sum(1 for score, _, _ in candidates if score >= EMAIL_HIGHLIGHT_MARQUEE_SCORE)
    limit = min(EMAIL_HIGHLIGHT_LIMIT, max(2, len(items) // 3, marquee))
    # The week's best evening or weekend show keeps a slot even in a heavy playoff week.
    show_waiting = any(getattr(first, 'event_type', '') != 'game' and _is_prime_time(first) for _, first, _ in candidates)
    picks: list[tuple[Union[Game, Event], str]] = []
    programs: set[str] = set()
    performances = 0
    for score, first, run in candidates:
        if len(picks) >= limit:
            break
        is_game = getattr(first, 'event_type', '') == 'game'
        program = split_team_name(first.team)[0].lower() if is_game else _show_name(first.title).lower()
        if program in programs or (not is_game and performances >= 2):
            continue
        if is_game and show_waiting and len(picks) >= limit - 1:
            continue
        show_waiting = show_waiting and is_game
        programs.add(program)
        performances += 0 if is_game else 1
        label = run_label(run)
        if is_game and label:
            # Several days of one tournament: name the tournament, not the first day's opponent.
            first = copy.copy(first)
            first.opponent = split_matchup(first.opponent)[1]
            if len({(item.location, item.drive_minutes) for item in run}) > 1:
                first.drive_minutes = None
        elif not is_game and len({item.title for item in run}) > 1:
            # Nights of one show with different lineups ('Spring Music Showcase: The 303, ...').
            first = copy.copy(first)
            first.title = first.team = _show_name(first.title)
        picks.append((first, label))

    return sorted(picks, key=lambda pick: chronological(pick[0]))


def _email_summary_html(items: List[Union[Game, Event]]) -> str:
    total = len(items)
    if not total:
        return "No events are on the calendar this week."
    home = sum(1 for item in items if getattr(item, 'is_home', False))
    if total == 1:
        return "<strong>One event</strong> this week" + (", on campus." if home else ".")
    lead = f"<strong>{total} events</strong> this week"
    if home == total:
        return f"{lead}, all on campus."
    if home == 0:
        return f"{lead}, all away from campus."
    return f"{lead}, {home} on campus."


def _email_preheader(items: List[Union[Game, Event]], highlights: list[tuple[Union[Game, Event], str]]) -> str:
    summary = re.sub(r'<[^>]+>', '', _email_summary_html(items))
    phrases = []
    for item, run_label in highlights:
        title, _level, detail = email_event_lines(item)
        day = run_label or datetime.strptime(item.date, '%b %d %Y').strftime('%a')
        opponent = detail.split(' · ')[0] if getattr(item, 'event_type', '') == 'game' and detail.startswith(('vs. ', 'at ')) else ''
        phrases.append(f"{day}: {title}{' ' + opponent if opponent else ''}")
    return ' '.join([summary] + ['; '.join(phrases)]).strip()


def _email_section_heading(text: str, *, top: int) -> str:
    return f'''
<tr><td class="px" style="padding:{top}px 28px 0 28px;"><h2 class="i" style="{_EMAIL_HEADING_STYLE}">{escape_html(text)}</h2></td></tr>'''


def _email_ruled_block(rows_html: str, *, top: int) -> str:
    return f'''
<tr><td class="px" style="padding:{top}px 28px 0 28px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td class="k" style="border-top:2px solid {EMAIL_INK};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{rows_html}
</table></td></tr></table></td></tr>'''


def _email_day_html(date_obj: datetime, rows_html: str, *, show_month: bool, empty: bool, top: int) -> str:
    color_class, color = ('i2', EMAIL_INK_MUTED) if empty else ('i', EMAIL_INK)
    month_html = (
        f'<br /><span style="font-family:{EMAIL_SANS};font-size:13px;line-height:16px;font-weight:600;">'
        f'{date_obj.strftime("%b")}</span>'
        if show_month
        else ''
    )
    return f'''
<tr><td class="px" style="padding:{top}px 28px 0 28px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td class="k" style="border-top:2px solid {EMAIL_INK};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
<td class="dc" width="64" valign="top" style="width:64px;padding:11px 0 0 0;">
<h3 class="{color_class}" style="margin:0;font-weight:400;color:{color};"><span style="font-family:{EMAIL_SANS};font-size:13px;line-height:16px;font-weight:600;">{date_obj.strftime("%a")}</span><br /><span class="num" style="font-family:{EMAIL_NUMERALS};font-size:40px;line-height:42px;font-weight:600;font-variant-numeric:lining-nums;">{date_obj.day}</span>{month_html}</h3>
</td>
<td valign="top">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{rows_html}
</table></td></tr></table>
</td></tr></table></td></tr>'''


def generate_html_email(
    games_by_date: Dict[str, List[Game]],
    date_range: str,
    sports_list: str,
    start_date: str,
    end_date: str,
    school_level: str = "",
    *,
    heading: str = "",
    intro_note: str = "",
    email_subject: str = "",
    copy_overrides: Optional[Dict[str, str]] = None,
    icon_base_url: str = "",
) -> str:
    """Render one audience's weekly email.

    Copy fields left blank render nothing; only the heading, highlights label, schedule
    label, and empty-day line have defaults. `also_on_schedule_label` named the old layout's
    non-featured list, which no longer exists, so it is not rendered. `sports_list` and
    `icon_base_url` are kept for callers but not rendered: SVG icons do not display in Gmail or Outlook.
    """
    overrides = {key: str(value or '').strip() for key, value in (copy_overrides or {}).items()}
    all_events = [event for events in games_by_date.values() for event in events]
    has_arts_events = any(is_performance(event) for event in all_events)
    is_middle_school = school_level == "Middle School"

    title_type = "Games and Performances This Week" if has_arts_events else "Games This Week"
    title_suffix = f" — {school_level}" if school_level else ""
    title_text = escape_html(email_subject or f"Kent Denver — {title_type} ({date_range}){title_suffix}")
    # Keep the last two words together so the heading never ends on a lone word ("Kent / Denver").
    heading_words = escape_html(heading or EMAIL_DEFAULT_HEADING).split(' ')
    heading_text = ' '.join(heading_words[:-2] + [f'<span style="white-space:nowrap;">{" ".join(heading_words[-2:])}</span>'])
    subline = escape_html(' · '.join(part for part in (school_level, date_range) if part))

    highlights = pick_email_highlights(all_events, is_middle_school=is_middle_school)
    preheader = escape_html(_email_preheader(all_events, highlights))
    summary_html = escape_html(overrides['hero_text']) if overrides.get('hero_text') else _email_summary_html(all_events)

    blocks: list[str] = [f'''
<tr><td class="px" bgcolor="{EMAIL_INK}" style="padding:26px 28px 24px 28px;background-color:{EMAIL_INK};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
<td width="64" valign="middle" style="width:64px;padding:0 18px 0 0;"><img src="{KDS_PRIMARY_LOGO_URL}" width="64" height="56" alt="Kent Denver School" style="display:block;width:64px;height:56px;border:0;" /></td>
<td valign="middle">
<h1 class="h1" style="margin:0;font-family:{EMAIL_SERIF};font-size:30px;line-height:33px;font-weight:600;color:#ffffff;">{heading_text}</h1>
<p style="margin:6px 0 0 0;font-size:14px;line-height:20px;color:#c3ccda;">{subline}</p>
</td></tr></table>
</td></tr>
<tr><td bgcolor="{EMAIL_RED}" height="4" style="height:4px;background-color:{EMAIL_RED};font-size:0;line-height:0;">&nbsp;</td></tr>''']

    note = str(intro_note or '').strip()
    note_html = (
        f'<p class="i2" style="margin:14px 0 0 0;font-size:15px;line-height:23px;color:{EMAIL_INK_SOFT};">'
        f'<strong class="i" style="color:{EMAIL_INK};">Note:</strong> {format_copy_html(note)}</p>'
        if note
        else ''
    )
    blocks.append(f'''
<tr><td class="px" style="padding:24px 28px 0 28px;">
<p class="i2" style="margin:0;font-size:16px;line-height:24px;color:{EMAIL_INK_SOFT};">{summary_html}</p>{note_html}
</td></tr>''')

    if overrides.get('intro_title') or overrides.get('intro_text'):
        intro_title_html = (
            f'<h2 class="i" style="{_EMAIL_HEADING_STYLE}margin-bottom:8px;">{escape_html(overrides["intro_title"])}</h2>'
            if overrides.get('intro_title')
            else ''
        )
        intro_text_html = (
            f'<p class="i2" style="margin:0;font-size:15px;line-height:23px;color:{EMAIL_INK_SOFT};">{format_copy_html(overrides["intro_text"])}</p>'
            if overrides.get('intro_text')
            else ''
        )
        blocks.append(f'''
<tr><td class="px" style="padding:28px 28px 0 28px;">{intro_title_html}{intro_text_html}</td></tr>''')

    if highlights:
        blocks.append(_email_section_heading(overrides.get('spotlight_label') or EMAIL_HIGHLIGHTS_LABEL, top=32))
        highlight_rows = []
        for item, run_label in highlights:
            weekday = datetime.strptime(item.date, '%b %d %Y').strftime('%a')
            highlight_rows.append(_email_highlight_html(item, run_label or f"{weekday} {format_event_time(item.time)}"))
        blocks.append(_email_ruled_block(''.join(highlight_rows), top=10))

    schedule_label = overrides.get('schedule_label') or (EMAIL_SCHEDULE_LABEL if highlights else '')
    if schedule_label and games_by_date:
        blocks.append(_email_section_heading(schedule_label, top=36))
    if any(_email_drive_mark(item) for item in all_events):
        blocks.append(f'''
<tr><td class="px i2 route-source" style="padding:12px 28px 0;font-size:11px;line-height:16px;color:{EMAIL_INK_MUTED};">
Drive times · {DRIVE_TIME_ATTRIBUTION_HTML}
</td></tr>''')

    empty_day_template = overrides.get('empty_day_template') or EMAIL_EMPTY_DAY_TEMPLATE
    all_dates = sorted(
        list(games_by_date.keys()) + get_missing_weekdays(games_by_date, start_date, end_date),
        key=lambda value: datetime.strptime(value, '%b %d %Y'),
    )
    previous_month = datetime.strptime(start_date, '%Y-%m-%d').month
    for index, date_str in enumerate(all_dates):
        date_obj = datetime.strptime(date_str, '%b %d %Y')
        top = 12 if index == 0 and schedule_label else (24 if index == 0 else 22)
        show_month = date_obj.month != previous_month
        previous_month = date_obj.month
        if date_str in games_by_date:
            day_rows = _email_day_rows(games_by_date[date_str])
            rows_html = ''.join(
                _email_row_html(
                    item,
                    '<br />'.join(_email_time_html(time_text) for time_text in times),
                    rule_below=row_index < len(day_rows) - 1,
                )
                for row_index, (item, times) in enumerate(day_rows)
            )
            blocks.append(_email_day_html(date_obj, rows_html, show_month=show_month, empty=False, top=top))
        else:
            empty_text = escape_html(empty_day_template.replace('{weekday}', date_obj.strftime('%A')))
            rows_html = f'''
<tr><td class="i2" style="padding:12px 0;font-size:14px;line-height:20px;color:{EMAIL_INK_MUTED};">{empty_text}</td></tr>'''
            blocks.append(_email_day_html(date_obj, rows_html, show_month=show_month, empty=True, top=top))

    if overrides.get('cta_title') or overrides.get('cta_text') or overrides.get('cta_eyebrow'):
        closing_title = (
            f'<h2 class="i" style="{_EMAIL_HEADING_STYLE}margin-bottom:8px;">{escape_html(overrides["cta_title"])}</h2>'
            if overrides.get('cta_title')
            else ''
        )
        lead = overrides.get('cta_eyebrow', '')
        if lead and lead[-1] not in '.!?:':
            lead += '.'
        lead_html = f'<strong class="i" style="color:{EMAIL_INK};">{escape_html(lead)}</strong> ' if lead else ''
        closing_text = (
            f'<p class="i2" style="margin:0;font-size:15px;line-height:23px;color:{EMAIL_INK_SOFT};">{lead_html}{format_copy_html(overrides.get("cta_text", ""))}</p>'
            if lead_html or overrides.get('cta_text')
            else ''
        )
        blocks.append(f'''
<tr><td class="px" style="padding:36px 28px 0 28px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td class="k" style="border-top:2px solid {EMAIL_INK};padding:16px 0 0 0;">{closing_title}{closing_text}</td></tr></table>
</td></tr>''')

    blocks.append(f'''
<tr><td class="px" style="padding:36px 28px 32px 28px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td class="r i2" style="border-top:1px solid {EMAIL_RULE};padding:16px 0 0 0;font-size:13px;line-height:20px;color:{EMAIL_INK_MUTED};">
Times and places can change. The latest schedules and scores are on the <a class="i" href="{ATHLETICS_SCHEDULE_URL}" style="color:{EMAIL_INK};text-decoration:underline;">Kent Denver athletics site</a>.<br />Student Leadership Media Team
</td></tr></table>
</td></tr>''')

    return f'''<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:o="urn:schemas-microsoft-com:office:office" lang="en" xml:lang="en">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<meta name="x-apple-disable-message-reformatting" />
<meta name="format-detection" content="telephone=no,address=no,email=no,date=no,url=no" />
<meta name="color-scheme" content="light dark" />
<meta name="supported-color-schemes" content="light dark" />
<meta name="has-arts-events" content="{str(has_arts_events).lower()}" />
<title>{title_text}</title>
<!--[if mso]><noscript><xml><o:OfficeDocumentSettings><o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml></noscript><![endif]-->
<!--[if !mso]><!--><link href="https://fonts.googleapis.com/css2?family=Crimson+Pro:wght@600&amp;family=Red+Hat+Text:wght@400;600;700&amp;display=swap" rel="stylesheet" type="text/css" /><!--<![endif]-->
<style type="text/css">
:root {{ color-scheme: light dark; supported-color-schemes: light dark; }}
body {{ margin: 0; padding: 0; -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%; }}
table, td {{ mso-table-lspace: 0pt; mso-table-rspace: 0pt; }}
img {{ border: 0; outline: none; text-decoration: none; -ms-interpolation-mode: bicubic; }}
a[x-apple-data-detectors] {{ color: inherit !important; text-decoration: none !important; }}
.route-source a {{ color: inherit; }}
@media only screen and (max-width: 620px) {{
  .outer {{ padding: 0 !important; }}
  .px {{ padding-left: 20px !important; padding-right: 20px !important; }}
  .h1 {{ font-size: 26px !important; line-height: 29px !important; }}
  .dc {{ width: 52px !important; }}
  .tc {{ width: 70px !important; }}
  .num {{ font-size: 34px !important; line-height: 36px !important; }}
}}
@media (prefers-color-scheme: dark) {{
  .bg {{ background-color: #0a1220 !important; }}
  .card {{ background-color: #111c2e !important; }}
  .i {{ color: #eef2f8 !important; }}
  .i2 {{ color: #aebbd0 !important; }}
  .r {{ border-color: #2a3a55 !important; }}
  .k {{ border-color: #c9d3e2 !important; }}
  .h {{ color: #ff8c8c !important; }}
  .drive-time {{ background-color: #203a5b !important; border-color: #617d9f !important; color: #eaf1fb !important; }}
  .sw {{ outline: 1px solid #6d7f9e !important; }}
}}
</style>
<!--[if mso]><style type="text/css">td, p, a, span, strong, h1, h2, h3 {{ font-family: Arial, sans-serif !important; mso-line-height-rule: exactly; }} h1, h2 {{ font-family: Georgia, serif !important; }} .num {{ font-family: 'Times New Roman', serif !important; }}</style><![endif]-->
</head>
<body class="bg i" style="margin:0;padding:0;background-color:{EMAIL_GROUND};color:{EMAIL_INK};">
<div style="display:none;max-height:0;overflow:hidden;mso-hide:all;">{preheader}{'&#847;&zwnj;&nbsp;' * 40}</div>
<table role="presentation" class="bg" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{EMAIL_GROUND}" style="background-color:{EMAIL_GROUND};">
<tr><td class="outer" align="center" style="padding:28px 0;">
<!--[if mso]><table role="presentation" width="600" align="center" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->
<table role="presentation" class="card i" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="width:100%;max-width:600px;margin:0 auto;background-color:#ffffff;font-family:{EMAIL_SANS};color:{EMAIL_INK};">{''.join(blocks)}
</table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr>
</table>
</body>
</html>'''

if __name__ == '__main__':
    main()
