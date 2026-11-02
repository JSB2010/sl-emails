#!/usr/bin/env python3
"""
Kent Denver Events Email Generator

Automatically scrapes the Kent Denver athletics website and arts events calendar to generate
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
import html
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timedelta
import re
from typing import List, Dict, Optional, Union
import sys
import os
from icalendar import Calendar

from sl_emails.config import FirestoreDraftPublishConfig
from sl_emails.domain.email_presets import ARTS_CONFIG, DEFAULT_ARTS_CONFIG, DEFAULT_SCHOOL_EVENT_CONFIG, DEFAULT_SPORT_CONFIG, SCHOOL_EVENT_CONFIG, SPORT_CONFIG
from sl_emails.domain.iconography import icon_public_url, normalize_icon_key
from .firestore_drafts import build_week_draft_document, upsert_week_draft

ATHLETICS_SCHEDULE_URL = "https://www.kentdenver.org/athletics-wellness/schedules-and-scores"
ATHLETICS_LOAD_MORE_URL = "https://www.kentdenver.org/fs/elements/{element_id}"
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


def render_optional_details_html(description: str, link: str, *, accent_color: str) -> str:
    clean_description = str(description or "").strip()
    clean_link = str(link or "").strip()
    if not clean_description and not clean_link:
        return ""

    parts: list[str] = []
    if clean_description:
        parts.append(
            f"""
                                              <p style="margin:8px 0 0 0;color:#4b5563;font-size:13px;line-height:20px;font-family:'Red Hat Text',Arial,sans-serif;">
                                                {format_copy_html(clean_description)}
                                              </p>"""
        )
    if clean_link:
        safe_link = escape_html(clean_link)
        parts.append(
            f"""
                                              <p style="margin:8px 0 0 0;font-size:13px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">
                                                <a href="{safe_link}" style="color:{accent_color};text-decoration:underline;font-weight:600;">More details</a>
                                              </p>"""
        )
    return "".join(parts)


def render_optional_list_details_html(description: str, link: str, *, accent_color: str) -> str:
    clean_description = str(description or "").strip()
    clean_link = str(link or "").strip()
    if not clean_description and not clean_link:
        return ""

    parts: list[str] = []
    if clean_description:
        parts.append(
            f"""
                                        <div class="text-secondary" style="margin-top:4px;color:#4b5563;font-size:12px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">
                                          {format_copy_html(clean_description)}
                                        </div>"""
        )
    if clean_link:
        safe_link = escape_html(clean_link)
        parts.append(
            f"""
                                        <div style="margin-top:4px;font-size:12px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">
                                          <a href="{safe_link}" style="color:{accent_color};text-decoration:underline;font-weight:600;">More details</a>
                                        </div>"""
        )
    return "".join(parts)

class Game:
    def __init__(self, team: str, opponent: str, date: str, time: str, location: str,
                 is_home: bool, sport: str, description: str = "", link: str = "", icon: str = ""):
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


def parse_games_from_soup(soup: BeautifulSoup, start_date: str, end_date: str) -> tuple[List[Game], Optional[datetime]]:
    """
    Parse games from BeautifulSoup object
    Returns: (list of games, latest game date found)
    """
    games = []
    latest_date = None

    # Find the games table
    games_table = soup.find('table')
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
    games_table = soup.find('table')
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


def scrape_athletics_schedule_with_load_more(
    start_date: str,
    end_date: str,
    *,
    initial_soup: Optional[BeautifulSoup] = None,
    initial_page_html: Optional[str] = None,
    seed_games: Optional[List[Game]] = None,
    seed_latest_date: Optional[datetime] = None,
) -> List[Game]:
    """
    Fetch additional athletics rows through Finalsite's load-more endpoint.
    """
    print("🔄 Stage 2: Fetching additional athletics rows via Finalsite load-more endpoint...")

    headers = build_kent_denver_headers()
    collected_games = list(seed_games or [])
    latest_date = seed_latest_date

    try:
        if initial_soup is None or initial_page_html is None:
            response = requests.get(ATHLETICS_SCHEDULE_URL, headers=headers, timeout=30)
            response.raise_for_status()
            initial_page_html = response.text
            initial_soup = BeautifulSoup(response.content, 'html.parser')
            initial_games, latest_date = parse_games_from_soup(initial_soup, start_date, end_date)
            collected_games = extend_unique_games(collected_games, initial_games)

        context = extract_load_more_context(initial_soup, initial_page_html)
        if not context:
            print("⚠️  Stage 2 skipped: no load-more metadata found on the athletics page")
            return collected_games

        end_dt = datetime.strptime(end_date, '%Y-%m-%d').date()
        next_start_row = context['start_row']
        requests_made = 0

        while next_start_row and requests_made < 50:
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
            page_games, page_latest_date = parse_games_from_soup(fragment_soup, start_date, end_date)
            collected_games = extend_unique_games(collected_games, page_games)

            if page_latest_date and (latest_date is None or page_latest_date > latest_date):
                latest_date = page_latest_date

            requests_made += 1
            if latest_date and latest_date >= end_dt:
                print(f"✅ Stage 2 fetched events through {latest_date}, covering the requested range")
                break

            next_button = fragment_soup.find('button', class_='fsLoadMoreButton')
            next_start_row = next_button.get('data-start-row') if next_button else None
            if next_start_row:
                print(f"   Retrieved additional athletics rows (request {requests_made}); continuing...")
            else:
                print(f"✅ Stage 2 exhausted the athletics load-more feed after {requests_made} request(s)")

        return collected_games

    except requests.RequestException as e:
        raise RuntimeError(f"Athletics schedule fetch failed while loading additional rows: {e}") from e


def scrape_athletics_schedule_with_selenium(start_date: str, end_date: str) -> List[Game]:
    """Legacy compatibility wrapper for the former Selenium-based Stage 2 fetch."""
    return scrape_athletics_schedule_with_load_more(start_date, end_date)


def scrape_athletics_schedule(start_date: str, end_date: str) -> List[Game]:
    """
    Two-stage scraping: Try BeautifulSoup first, then use Finalsite's load-more endpoint.

    Stage 1: Quick scrape with BeautifulSoup (fast)
    Stage 2: Use the non-browser load-more endpoint if we need more events (thorough)
    """
    url = ATHLETICS_SCHEDULE_URL

    # STAGE 1: Try BeautifulSoup first (fast method)
    print("📥 Stage 1: Quick fetch with BeautifulSoup...")
    try:
        headers = build_kent_denver_headers()
        response = requests.get(url, headers=headers, timeout=30)
        response.raise_for_status()

        soup = BeautifulSoup(response.content, 'html.parser')
        games, latest_date = parse_games_from_soup(soup, start_date, end_date)

        end_dt = datetime.strptime(end_date, '%Y-%m-%d').date()

        # Check if we need Stage 2
        if games and latest_date and latest_date >= end_dt:
            print(f"✅ Stage 1 successful! Found {len(games)} games covering the date range")
            return games
        else:
            if not games:
                print(f"⚠️  Stage 1: No games found in date range")
            else:
                print(f"⚠️  Stage 1: Latest event is {latest_date}, but need events until {end_dt}")
            print("🔄 Moving to Stage 2: Finalsite load-more endpoint...")
            return scrape_athletics_schedule_with_load_more(
                start_date,
                end_date,
                initial_soup=soup,
                initial_page_html=response.text,
                seed_games=games,
                seed_latest_date=latest_date,
            )

    except requests.RequestException as e:
        print(f"⚠️  Stage 1 failed: {e}")
        print("🔄 Moving to Stage 2: Finalsite load-more endpoint...")

    # STAGE 2: Use Finalsite's load-more endpoint
    return scrape_athletics_schedule_with_load_more(start_date, end_date)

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


def ical_end_date(component, start_value):
    """Last calendar day an iCal event covers. DTEND is exclusive for all-day events."""
    start_day = start_value.date() if isinstance(start_value, datetime) else start_value
    end_value = getattr(component.get('dtend'), 'dt', None)
    if end_value is None:
        return start_day
    if isinstance(end_value, datetime):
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

        for component in cal.walk():
            if component.name == "VEVENT":
                try:
                    # Extract event details
                    summary = str(component.get('summary', 'Untitled Event'))
                    location = str(component.get('location', 'TBA'))

                    # Handle date/time
                    dtstart = component.get('dtstart')
                    if dtstart:
                        event_dt = dtstart.dt

                        # Handle both date and datetime objects
                        if isinstance(event_dt, datetime):
                            event_date = event_dt.date()
                            event_time = event_dt.strftime('%I:%M %p').lstrip('0')
                        else:
                            event_date = event_dt
                            event_time = 'All Day'

                        # Check if event is in our date range
                        if start_dt <= event_date <= end_dt:
                            # Format date to match Game format
                            date_str = event_date.strftime('%b %d %Y')

                            # Determine category
                            category = extract_arts_category(summary)

                            event = Event(
                                title=summary,
                                date=date_str,
                                time=event_time,
                                location=location,
                                category=category
                            )
                            event.source_id = ical_source_id(component)
                            event.end_date = ical_end_date(component, event_dt).strftime('%b %d %Y')
                            events.append(event)

                except Exception as e:
                    print(f"Error parsing arts event: {e}")
                    continue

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
        date_key = game.date
        if date_key not in games_by_date:
            games_by_date[date_key] = []
        games_by_date[date_key].append(game)

    return games_by_date


def generate_featured_event_card_html(event: Event, *, icon_base_url: str = "") -> str:
    '''Generate HTML for a featured arts event card'''
    event_config = event.get_sport_config()
    category_label = event.category.title()
    icon_html = build_icon_html(event_config.get('icon'), f"{category_label} icon", size=22, icon_base_url=icon_base_url)
    details_html = render_optional_details_html(event.description, event.link, accent_color=event_config['border_color'])

    return f'''
                              <tr>
                                <td style="padding:6px 0;">
                                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="card-bg" style="border:1px solid #e5e7eb;border-radius:10px;background:#ffffff;overflow:hidden;">
                                    <tr>
                                      <td style="height:6px;background:{event_config['border_color']};font-size:1px;line-height:1px;">&nbsp;</td>
                                    </tr>
                                    <tr>
                                      <td style="padding:16px;">
                                        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                                          <tr>
                                            <td style="width:36px;vertical-align:top;">
                                              <div style="width:36px;height:36px;border-radius:50%;background:#f3f4f6;text-align:center;line-height:36px;">{icon_html}</div>
                                            </td>
                                            <td style="padding-left:12px;">
                                              <span style="display:inline-block;padding:3px 10px;border-radius:4px;background:#e0e7ff;color:#3730a3;font-size:11px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;">Event</span>
                                              <div class="text-primary" style="margin:8px 0 4px 0;color:#041e42;font-family:'Crimson Pro',Georgia,'Times New Roman',serif;font-size:18px;line-height:22px;font-weight:700;">{escape_html(event.title)}</div>
                                              <p class="text-secondary" style="margin:0;color:#4b5563;font-size:14px;line-height:20px;font-family:'Red Hat Text',Arial,sans-serif;">{escape_html(category_label)}</p>
                                              <p style="margin:6px 0 0 0;color:#6b7280;font-size:13px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">{escape_html(event.time)} &middot; {escape_html(event.location)}</p>{details_html}
                                            </td>
                                          </tr>
                                        </table>
                                      </td>
                                    </tr>
                                  </table>
                                </td>
                              </tr>'''

def generate_featured_game_card_html(game: Game, *, icon_base_url: str = "") -> str:
    '''Generate HTML for a featured game card (single column)'''
    sport_config = game.get_sport_config()
    icon_html = build_icon_html(sport_config.get('icon'), f"{game.sport.title()} icon", size=22, icon_base_url=icon_base_url)
    is_varsity = is_varsity_game(game.team)
    details_html = render_optional_details_html(game.description, game.link, accent_color=sport_config['border_color'])

    # Home/Away badge
    if game.is_home:
        badge_bg, badge_color, badge_text = '#dcfce7', '#166534', 'Home'
    else:
        badge_bg, badge_color, badge_text = '#fef3c7', '#92400e', 'Away'

    # Varsity badge (conditional)
    varsity_badge = ''
    if is_varsity:
        varsity_badge = '<span style="display:inline-block;margin-left:8px;padding:3px 10px;border-radius:4px;background:#eff6ff;color:#1e40af;font-family:\'Red Hat Text\',Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;">Varsity</span>'

    return f'''
                              <tr>
                                <td style="padding:6px 0;">
                                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="card-bg" style="border:1px solid #e5e7eb;border-radius:10px;background:#ffffff;overflow:hidden;">
                                    <tr>
                                      <td style="height:6px;background:{sport_config['border_color']};font-size:1px;line-height:1px;">&nbsp;</td>
                                    </tr>
                                    <tr>
                                      <td style="padding:16px;">
                                        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                                          <tr>
                                            <td style="width:36px;vertical-align:top;">
                                              <div style="width:36px;height:36px;border-radius:50%;background:#f3f4f6;text-align:center;line-height:36px;">{icon_html}</div>
                                            </td>
                                            <td style="padding-left:12px;">
                                              <table role="presentation" cellpadding="0" cellspacing="0"><tr><td>
                                                <span style="display:inline-block;padding:3px 10px;border-radius:4px;background:{badge_bg};color:{badge_color};font-size:11px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;">{badge_text}</span>{varsity_badge}
                                              </td></tr></table>
                                              <div class="text-primary" style="margin:8px 0 4px 0;color:#041e42;font-family:'Crimson Pro',Georgia,'Times New Roman',serif;font-size:18px;line-height:22px;font-weight:700;">{escape_html(game.team)}</div>
                                              <p class="text-secondary" style="margin:0;color:#4b5563;font-size:14px;line-height:20px;font-family:'Red Hat Text',Arial,sans-serif;">vs. {escape_html(game.opponent)}</p>
                                              <p style="margin:6px 0 0 0;color:#6b7280;font-size:13px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">{escape_html(game.time)} &middot; {escape_html(game.location)}</p>{details_html}
                                            </td>
                                          </tr>
                                        </table>
                                      </td>
                                    </tr>
                                  </table>
                                </td>
                              </tr>'''

def generate_other_event_list_item_html(event: Event) -> str:
    '''Generate HTML for an arts event in the compact list format'''
    event_config = event.get_sport_config()
    category_label = event.category.title()
    details_html = render_optional_list_details_html(event.description, event.link, accent_color=event_config['border_color'])

    return f'''
                              <tr>
                                <td class="touch-target" style="padding:16px 0;border-top:1px solid #f3f4f6;">
                                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                                    <tr>
                                      <td style="width:16px;vertical-align:top;padding-top:4px;">
                                        <div style="width:8px;height:8px;border-radius:50%;background:{event_config['border_color']};margin:0 auto;" role="img" aria-label="{category_label}"></div>
                                      </td>
                                      <td style="padding-left:8px;vertical-align:top;">
                                        <div class="text-primary" style="color:#041e42;font-family:'Crimson Pro',Georgia,'Times New Roman',serif;font-weight:600;font-size:15px;line-height:20px;">{escape_html(event.title)}</div>
                                        <div class="text-secondary" style="margin-top:2px;color:#6b7280;font-size:13px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">{escape_html(category_label)} &middot; {escape_html(event.location)}</div>{details_html}
                                      </td>
                                      <td style="text-align:right;vertical-align:top;white-space:nowrap;padding-left:12px;">
                                        <span class="text-primary" style="color:#041e42;font-size:13px;font-weight:600;font-family:'Red Hat Text',Arial,sans-serif;">{escape_html(event.time)}</span>
                                      </td>
                                    </tr>
                                  </table>
                                </td>
                              </tr>'''

def generate_other_game_list_item_html(game: Game) -> str:
    '''Generate HTML for a game in the compact list format'''
    sport_config = game.get_sport_config()
    home_away = "Home" if game.is_home else "Away"
    details_html = render_optional_list_details_html(game.description, game.link, accent_color=sport_config['border_color'])

    return f'''
                              <tr>
                                <td class="touch-target" style="padding:16px 0;border-top:1px solid #f3f4f6;">
                                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                                    <tr>
                                      <td style="width:16px;vertical-align:top;padding-top:4px;">
                                        <div style="width:8px;height:8px;border-radius:50%;background:{sport_config['border_color']};margin:0 auto;" role="img" aria-label="{game.sport.title()}"></div>
                                      </td>
                                      <td style="padding-left:8px;vertical-align:top;">
                                        <div class="text-primary" style="color:#041e42;font-family:'Crimson Pro',Georgia,'Times New Roman',serif;font-weight:600;font-size:15px;line-height:20px;">{escape_html(game.team)}</div>
                                        <div class="text-secondary" style="margin-top:2px;color:#6b7280;font-size:13px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">vs. {escape_html(game.opponent)} &middot; {home_away} &middot; {escape_html(game.location)}</div>{details_html}
                                      </td>
                                      <td style="text-align:right;vertical-align:top;white-space:nowrap;padding-left:12px;">
                                        <span class="text-primary" style="color:#041e42;font-size:13px;font-weight:600;font-family:'Red Hat Text',Arial,sans-serif;">{escape_html(game.time)}</span>
                                      </td>
                                    </tr>
                                  </table>
                                </td>
                              </tr>'''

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

    # Check for explicit varsity indicators
    varsity_indicators = ['varsity', 'var']

    # If it explicitly says varsity, it's varsity
    if any(indicator in team_lower for indicator in varsity_indicators):
        return True

    # If it has JV, C Team, or grade level indicators, it's not varsity
    non_varsity_indicators = ['jv', 'junior varsity', 'c team', '6th', '7th', '8th', 'middle school', 'ms']
    if any(indicator in team_lower for indicator in non_varsity_indicators):
        return False

    # For middle school games, nothing is "varsity"
    if is_middle_school_game(team_name):
        return False

    # If no specific level is mentioned and it's upper school, assume varsity
    return True

def is_featured_game(game: Union[Game, Event], is_middle_school: bool) -> bool:
    """Determine if a game or event should be featured (prioritized)"""
    # Arts events are always featured
    if isinstance(game, Event):
        return True

    if is_middle_school:
        # For middle school, only prioritize home games
        return game.is_home
    else:
        # For upper school, prioritize home games OR varsity games
        return game.is_home or is_varsity_game(game.team)

def categorize_games_by_priority(games: List[Union[Game, Event]], is_middle_school: bool) -> tuple[List[Union[Game, Event]], List[Union[Game, Event]]]:
    """Separate games and events into featured and other categories"""
    featured_games = []
    other_games = []

    for game in games:
        if is_featured_game(game, is_middle_school):
            featured_games.append(game)
        else:
            other_games.append(game)

    return featured_games, other_games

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

def get_dynamic_text_variations(start_date: str, has_arts_events: bool = False) -> Dict[str, str]:
    """
    Get dynamic text variations based on the week and whether there are arts events

    TEXT VARIATION LOGIC:
    - Uses ISO week number (1-53) from the Monday start date as the selection key
    - All text components (hero, CTA, intro) rotate IN SYNC using the same week number
    - Uses modulo operation to cycle through available variations
    - Example: Week 40 with 8 hero texts uses hero_texts[40 % 8] = hero_texts[0]
    - Example: Week 41 with 8 hero texts uses hero_texts[41 % 8] = hero_texts[1]

    SYNCHRONIZATION:
    - All components use the same week_number, so they rotate together
    - Week 1: All use variation 0, Week 2: All use variation 1, etc.
    - This ensures consistent "tone" across all text in a single email

    DETERMINISTIC:
    - Same week always produces same text combination
    - Reproducible across multiple runs for the same date range

    ARTS EVENTS:
    - If has_arts_events=True, uses text variations that mention both sports and performances
    - If has_arts_events=False, uses text variations that only mention sports
    """
    # Use the Monday date to determine which variation to use
    monday_date = datetime.strptime(start_date, '%Y-%m-%d')
    week_number = monday_date.isocalendar()[1]  # ISO week number

    # Hero text variations - Different sets for sports-only vs sports+arts
    if has_arts_events:
        # Hero texts when there are BOTH sports and arts events
        hero_texts = [
            "Sun Devil students are busy on the courts, fields, and stages this week with {sport_count} events on the calendar.",
            "It's a full campus schedule with {sport_count} chances to watch our athletes compete and our performers share their work.",
            "From rehearsals to walkthroughs, students have prepared for {sport_count} games and performances this week.",
            "Take a look at the {sport_count} competitions and shows happening around Kent Denver and stop by when you can.",
            "Our community comes together for {sport_count} athletic and arts events this week, and every clap or quiet audience helps.",
            "Here is what is happening: {sport_count} events that highlight how our students balance practices, classes, and creativity.",
            "We have {sport_count} upcoming games and performances that reflect the time our students have invested this season.",
            "It is another busy stretch on campus with {sport_count} events where Sun Devils play, perform, and support one another.",
            "Fields, courts, rehearsal rooms, and stages are active this week with {sport_count} student-led events.",
            "Thanks for checking the schedule; {sport_count} competitions and performances await over the next few days."
        ]
    else:
        # Hero texts when there are ONLY sports (no arts events)
        hero_texts = [
            "Sun Devil teams have {sport_count} games this week, and we appreciate every familiar face on the sidelines.",
            "It's a steady slate of {sport_count} matchups across campus and around Colorado.",
            "Here is a look at {sport_count} contests our athletes have been preparing for this week.",
            "Practice has been focused, and now {sport_count} games are on deck.",
            "This week features {sport_count} competitions that show how hard our teams have been working.",
            "We have {sport_count} games ahead, and every cheer or quick check in makes a difference.",
            "It is another busy stretch for Kent Denver athletics with {sport_count} scheduled matchups.",
            "Keep an eye on these {sport_count} games and drop by if you are nearby.",
            "Our athletes step into {sport_count} contests this week, and encouragement goes a long way.",
            "Sharing this list of {sport_count} games helps rides, cheering sections, and coverage come together."
        ]

    # CTA text variations - Different sets for sports-only vs sports+arts
    if has_arts_events:
        # CTA texts when there are BOTH sports and arts events
        cta_texts = [
            "Stay for a quarter, a song, or one scene when you can; students notice familiar faces.",
            "If you know someone performing or competing, share the schedule so they have company in the stands.",
            "Offer a ride, snap a quick photo, or send a text afterward to let students know you saw their work.",
            "Spread the word about these games and shows so classmates and families can plan together.",
            "Check with coaches or directors if you have time to help with scorekeeping, tickets, or simple setup.",
            "Bring someone who has never been to a Kent Denver event and show them what an ordinary week looks like.",
            "If travel keeps you away, send a note of encouragement or share a highlight with the team or ensemble.",
            "A simple clap or quiet cheer is enough; the goal is to let students know their effort is seen.",
            "Consider staying a few minutes after an event to thank staff or help reset equipment.",
            "Share photos or quick recaps so performers and athletes feel the community following along."
        ]
    else:
        # CTA texts when there are ONLY sports (no arts events)
        cta_texts = [
            "Stop by for a half, an inning, or even a few serves; athletes notice support.",
            "Share the schedule with teammates' families so carpools and cheering sections are easy to build.",
            "Offer a ride or help gather gear after games if you have a few minutes.",
            "If you cannot attend, send a quick note to the team wishing them luck.",
            "Check with coaches about small volunteer needs like scoreboard help or snacks.",
            "Bring a classmate or neighbor who has not seen Sun Devil athletics yet.",
            "Post or forward final scores so the community stays informed.",
            "A calm word on the sideline can help students reset between plays.",
            "Stick around to thank officials and staff who make these games possible.",
            "Wear school colors during the week so athletes know the community is thinking about them."
        ]

    # Intro text variations - Different sets for sports-only vs sports+arts
    if has_arts_events:
        # Intro texts when there are BOTH sports and arts events
        intro_texts = [
            "These are the games and performances on the calendar this week, grouped by day for quick reference.",
            "Use this list to plan carpools, coordinate call times, or simply know where students will be.",
            "Times and locations can shift, so double check details with the team or ensemble before leaving.",
            "Feel free to forward this rundown to grandparents, siblings, or friends who want to follow along.",
            "We include both athletics and arts so you can see how the week fits together.",
            "Bookmark this note if you are tracking rehearsals, contests, and travel in one place.",
            "Thank you for being flexible when events are added or weather creates last minute changes.",
            "Let us know if you spot a correction so we can keep the shared schedule accurate.",
            "Showing up for even one of these events helps keep the community connected.",
            "If you take photos or capture sound, please share them with the students and coaches afterward."
        ]
    else:
        # Intro texts when there are ONLY sports (no arts events)
        intro_texts = [
            "These are the games on the calendar this week, organized by day for easy planning.",
            "Use this schedule to line up rides, meals, and meetups around each matchup.",
            "Times and locations can change, so confirm details with the coaching staff before leaving.",
            "Forward this email to families or classmates who might want to follow along.",
            "We highlight every level so you can see how the week flows from middle school to varsity.",
            "Bookmark this note if you are tracking practice wrap ups, travel plans, and game times.",
            "Thanks for being patient when weather or brackets require quick adjustments.",
            "Send updates our way if you notice a typo or a result that should be added.",
            "Showing up for even a portion of a game helps students feel supported.",
            "If you capture photos or film, share them with the team so everyone can relive the moment."
        ]

    # Main title variations (8) - Simple and professional
    title_variations = [
        "Games This Week",
        "This Week's Games",
        "Kent Denver Athletics",
        "Sun Devil Sports",
        "Weekly Games",
        "Athletic Events",
        "Sports This Week",
        "Sun Devil Schedule"
    ]

    # CTA button text variations (10) - Kent Denver specific with appropriate tone
    cta_button_texts = [
        "Plan Your Week",
        "Share The Schedule",
        "Bring A Friend",
        "Offer A Ride",
        "Check Directions",
        "Mark Your Calendar",
        "Send Encouragement",
        "Help On Game Day",
        "Stay For A Bit",
        "Pitch In"
    ]

    # CTA header variations (10) - More creative and Kent Denver specific
    cta_headers = [
        "Thanks For Showing Up",
        "Bring Someone Along",
        "Small Crowds Matter",
        "Faces In The Stands",
        "Support On And Off Campus",
        "Quiet Cheers Count",
        "Neighbors In The Seats",
        "Help When You Can",
        "Keep The Updates Coming",
        "Sun Devils Notice"
    ]

    # Use week number to select variations (modulo to cycle through options)
    hero_text = hero_texts[week_number % len(hero_texts)]
    cta_text = cta_texts[week_number % len(cta_texts)]
    intro_text = intro_texts[week_number % len(intro_texts)]
    title_text = title_variations[week_number % len(title_variations)]
    cta_button_text = cta_button_texts[week_number % len(cta_button_texts)]
    cta_header_text = cta_headers[week_number % len(cta_headers)]

    return {
        'hero_text': hero_text,
        'cta_text': cta_text,
        'intro_text': intro_text,
        'title_text': title_text,
        'cta_button_text': cta_button_text,
        'cta_header_text': cta_header_text
    }

def main():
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

    print("🔍 Scraping games from Kent Denver athletics website...")
    games = scrape_athletics_schedule(start_date, end_date)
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
    middle_school_events, upper_school_events = separate_games_by_school(all_events)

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
        document_path = upsert_week_draft(
            document=draft_document,
            access_token=firestore_publish_config.access_token,
            project_id=firestore_publish_config.project_id,
            database_id=firestore_publish_config.database_id,
            collection=firestore_publish_config.collection_name,
        )
        print(f"✅ Firestore draft upserted: {document_path}")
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
    """Generate the complete HTML email"""

    # Check if there are any arts events
    all_events = [game for games in games_by_date.values() for game in games]
    has_arts_events = any(isinstance(event, Event) for event in all_events)

    # Get dynamic text variations based on whether there are arts events
    text_variations = get_dynamic_text_variations(start_date, has_arts_events)
    overrides = dict(copy_overrides or {})
    sport_count = len(set(game.sport for games in games_by_date.values() for game in games))
    total_events = len(all_events)
    home_events = sum(1 for event in all_events if getattr(event, 'is_home', False))
    away_events = total_events - home_events
    arts_events_count = sum(1 for event in all_events if isinstance(event, Event))

    summary_metrics = [
        {'label': 'Events Scheduled', 'value': total_events, 'color': '#041e42'}
    ]
    if home_events:
        summary_metrics.append({'label': 'Home On Campus', 'value': home_events, 'color': '#13cf97'})
    if away_events:
        summary_metrics.append({'label': 'Travel / Away', 'value': away_events, 'color': '#a11919'})
    if arts_events_count:
        summary_metrics.append({'label': 'Performances', 'value': arts_events_count, 'color': '#0066ff'})

    summary_cells = ''.join(
        f'''
                <td class="metric-badge" style="display:inline-block;padding:4px;">
                  <table role="presentation" cellpadding="0" cellspacing="0" class="card-bg" style="border:1px solid #e5e7eb;border-radius:8px;background:#ffffff;">
                    <tr>
                      <td style="padding:10px 14px;white-space:nowrap;">
                        <table role="presentation" cellpadding="0" cellspacing="0">
                          <tr>
                            <td style="width:8px;vertical-align:middle;">
                              <div style="width:8px;height:8px;border-radius:50%;background:{metric['color']};"></div>
                            </td>
                            <td style="padding-left:8px;vertical-align:middle;">
                              <span style="color:#6b7280;font-size:11px;letter-spacing:.1em;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;font-weight:500;">{metric['label']}</span>
                            </td>
                            <td style="padding-left:10px;vertical-align:middle;">
                              <span style="color:#041e42;font-size:18px;font-weight:700;font-family:'Crimson Pro',Georgia,serif;">{metric['value']}</span>
                            </td>
                          </tr>
                        </table>
                      </td>
                    </tr>
                  </table>
                </td>'''
        for metric in summary_metrics
    )

    # HTML header and hero section
    title_suffix = f" — {school_level}" if school_level else ""
    # Determine title based on whether there are arts events
    title_type = "Games and Performances This Week" if has_arts_events else "Games This Week"
    hero_heading = escape_html(heading or text_variations['title_text'])
    hero_text = escape_html(str(overrides.get("hero_text") or "").strip() or text_variations['hero_text'].format(sport_count=total_events))
    intro_title = escape_html(str(overrides.get("intro_title") or "").strip() or "This week at a glance")
    intro_text = escape_html(str(overrides.get("intro_text") or "").strip() or text_variations['intro_text'])
    spotlight_label = escape_html(str(overrides.get("spotlight_label") or "").strip() or "Spotlight")
    schedule_label = escape_html(str(overrides.get("schedule_label") or "").strip() or "Schedule")
    also_on_schedule_label = escape_html(str(overrides.get("also_on_schedule_label") or "").strip() or "Also on the schedule")
    cta_eyebrow = escape_html(str(overrides.get("cta_eyebrow") or "").strip() or text_variations['cta_button_text'])
    cta_title = escape_html(str(overrides.get("cta_title") or "").strip() or text_variations['cta_header_text'])
    cta_text = escape_html(str(overrides.get("cta_text") or "").strip() or text_variations['cta_text'])
    empty_day_template = str(overrides.get("empty_day_template") or "").strip() or "No events scheduled for {weekday}."
    note_html = (
        f'''
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="body-bg" style="background:#f5f5f5;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td style="padding:0 0 26px 0;">
                      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="card-bg" style="border:1px solid #e5e7eb;border-radius:10px;background:#ffffff;">
                        <tr>
                          <td style="padding:20px 24px;">
                            <div style="font-size:11px;letter-spacing:.18em;color:#165191;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;font-weight:700;margin-bottom:8px;">Additional note</div>
                            <p class="text-secondary" style="margin:0;color:#4b5563;font-size:14px;line-height:22px;font-family:'Red Hat Text',Arial,sans-serif;">
                              {format_copy_html(intro_note.strip())}
                            </p>
                          </td>
                        </tr>
                      </table>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>
'''
        if str(intro_note or "").strip()
        else ""
    )
    title_text = escape_html(email_subject or f"Kent Denver — {title_type} ({date_range}){title_suffix}")

    html = f'''<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" lang="en" xml:lang="en" style="margin:0;padding:0;">
  <head>
    <meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta name="x-apple-disable-message-reformatting" />
    <meta name="format-detection" content="telephone=no,address=no,email=no,date=no,url=no" />
    <meta name="color-scheme" content="light dark" />
    <meta name="supported-color-schemes" content="light dark" />
    <meta name="has-arts-events" content="{str(has_arts_events).lower()}" />
    <title>{title_text}</title>
    <!--[if !mso]><!-->
    <link href="https://fonts.googleapis.com/css2?family=Crimson+Pro:wght@400;600;700&family=Red+Hat+Text:wght@400;500;600;700&display=swap" rel="stylesheet">
    <!--<![endif]-->
    <style>
      @import url('https://fonts.googleapis.com/css2?family=Crimson+Pro:wght@400;600;700&family=Red+Hat+Text:wght@400;500;600;700&display=swap');

      body, table, td, a {{ -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%; }}
      table, td {{ mso-table-lspace: 0pt; mso-table-rspace: 0pt; }}
      img {{ -ms-interpolation-mode: bicubic; border: 0; height: auto; line-height: 100%; outline: none; text-decoration: none; }}
      table {{ border-collapse: collapse !important; }}
      body {{ margin: 0 !important; padding: 0 !important; background-color: #f5f5f5; color: #1f2933; font-family: 'Red Hat Text', 'Helvetica Neue', Arial, sans-serif; }}

      .hero-title {{ font-family: 'Crimson Pro', Georgia, 'Times New Roman', serif; font-size: 30px; line-height: 36px; }}
      .day-title {{ font-family: 'Crimson Pro', Georgia, 'Times New Roman', serif; }}
      .day-heading {{ font-size: 20px; line-height: 26px; }}
      .inner {{ width: 92%; max-width: 720px; margin: 0 auto; }}
      .stack {{ display: table-cell; vertical-align: top; }}
      .pad {{ padding: 28px 0; }}
      .metric-badge {{ display: inline-block; vertical-align: top; }}
      a {{ color: #041e42; text-decoration: underline; }}

      #outlook a {{ padding: 0; }}
      .ReadMsgBody {{ width: 100%; }}
      .ExternalClass {{ width: 100%; }}
      .ExternalClass, .ExternalClass p, .ExternalClass span, .ExternalClass font, .ExternalClass td, .ExternalClass div {{ line-height: 100%; }}
      #bodyTable {{ margin: 0; padding: 0; width: 100% !important; line-height: 100% !important; }}

      @media only screen and (max-width: 600px) {{
        .stack {{ display: block !important; width: 100% !important; }}
        .pad {{ padding: 18px 0 !important; }}
        .inner {{ width: 94% !important; max-width: 94% !important; }}
        .hero-title {{ font-size: 24px !important; line-height: 30px !important; }}
        .day-heading {{ font-size: 18px !important; line-height: 24px !important; }}
        .metric-badge {{ display: inline-block !important; width: 48% !important; margin-bottom: 8px !important; }}
        .touch-target {{ min-height: 44px !important; }}
        .cta-button {{ display: block !important; text-align: center !important; }}
      }}

      @media (prefers-color-scheme: dark) {{
        .body-bg {{ background-color: #1a1a2e !important; }}
        .card-bg {{ background-color: #16213e !important; border-color: #2a2a4a !important; }}
        .text-primary {{ color: #e2e8f0 !important; }}
        .text-secondary {{ color: #94a3b8 !important; }}
        .hero-bg {{ background-color: #0a1628 !important; }}
        .footer-bg {{ background-color: #0a1628 !important; }}
      }}
    </style>
    <!--[if mso]>
    <style type="text/css">
      .fallback-font {{ font-family: Arial, sans-serif !important; }}
    </style>
    <![endif]-->
  </head>
  <body dir="ltr" style="margin:0;padding:0;background:#f5f5f5;">
    <!-- Preheader (hidden) -->
    <div style="display:none;visibility:hidden;opacity:0;color:transparent;height:0;width:0;overflow:hidden;mso-hide:all;font-size:1px;line-height:1px;max-height:0px;max-width:0px;">
      {school_level + " " if school_level else ""}Weekly update for {date_range} — {total_events} events including {sports_list}.&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;
    </div>

    <!-- Full-bleed outer wrapper -->
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="body-bg" style="background:#f5f5f5;">
      <tr>
        <td align="center">

          <!-- HERO -->
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="hero-bg" style="background:#041e42;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td class="pad" style="padding:32px 0 28px 0;">
                      <img src="{KDS_PRIMARY_LOGO_URL}" alt="Kent Denver School logo" width="160" style="display:block;margin-bottom:16px;" border="0" />
                      <div style="font-size:11px;letter-spacing:.28em;color:#f2b900;text-transform:uppercase;margin-bottom:8px;font-family:'Red Hat Text',Arial,sans-serif;font-weight:600;">Weekly Update</div>
                      <h1 class="hero-title fallback-font" style="margin:0 0 12px 0;color:#ffffff;font-weight:700;">
                        {hero_heading}{escape_html(title_suffix)}
                      </h1>
                      <p style="margin:0;color:#cbd5e1;font-size:15px;line-height:24px;font-family:'Red Hat Text',Arial,sans-serif;">
                        {hero_text}
                      </p>
                      <div style="margin-top:20px;">
                        <span style="display:inline-block;padding:8px 16px;border-radius:999px;background:#f2b900;color:#041e42;font-size:12px;font-weight:700;letter-spacing:.2em;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;">
                          {date_range}
                        </span>
                      </div>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>

          <!-- SNAPSHOT -->
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="body-bg" style="background:#f5f5f5;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td style="padding:16px 0 12px 0;text-align:center;">
                      <table role="presentation" align="center" cellpadding="0" cellspacing="0" style="margin:0 auto;">
                        <tr>
{summary_cells}
                        </tr>
                      </table>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>

          <!-- INTRO TEXT -->
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="body-bg" style="background:#f5f5f5;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td class="pad" style="padding:0 0 26px 0;">
                      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="card-bg" style="border:1px solid #e5e7eb;border-radius:10px;background:#ffffff;">
                        <tr>
                          <td style="padding:24px 28px;">
                            <h2 class="text-primary" style="margin:0 0 8px 0;color:#041e42;font-family:'Crimson Pro', Georgia, 'Times New Roman', serif;font-weight:700;font-size:22px;line-height:28px;">
                              {intro_title}
                            </h2>
                            <p class="text-secondary" style="margin:0;color:#4b5563;font-size:14px;line-height:22px;font-family:'Red Hat Text',Arial,sans-serif;">
                              {intro_text}
                            </p>
                          </td>
                        </tr>
                      </table>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>
{note_html}
'''

    # Generate content for each day with prioritized sections
    sorted_dates = sorted(games_by_date.keys(), key=lambda x: datetime.strptime(x, '%b %d %Y'))
    missing_weekdays = get_missing_weekdays(games_by_date, start_date, end_date)
    is_middle_school = school_level == "Middle School"

    # Combine game dates and missing dates, then sort
    all_dates = sorted_dates + missing_weekdays
    all_dates_sorted = sorted(all_dates, key=lambda x: datetime.strptime(x, '%b %d %Y'))

    for i, date_str in enumerate(all_dates_sorted):
        # Check if this is a day with games or a missing day
        has_games = date_str in games_by_date

        if has_games:
            games_for_date = games_by_date[date_str]
            # Categorize games by priority
            featured_games, other_games = categorize_games_by_priority(games_for_date, is_middle_school)
        else:
            games_for_date = []
            featured_games, other_games = [], []

        # Format date for display
        date_obj = datetime.strptime(date_str, '%b %d %Y')
        formatted_date = date_obj.strftime('%A, %B %d')

        # Add subtle spacing between days
        if i > 0:
            html += '''
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="body-bg" style="background:#f5f5f5;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td style="padding:6px 0;"></td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>
'''

        html += f'''
          <!-- {formatted_date.upper()} -->
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="body-bg" style="background:#f5f5f5;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td style="padding:16px 0 0 0;">
                      <h3 class="day-title day-heading text-primary" style="margin:0 0 12px 0;color:#041e42;font-family:'Crimson Pro',Georgia,'Times New Roman',serif;font-weight:700;font-size:20px;line-height:26px;">
                        {formatted_date}
                      </h3>
                    </td>
                  </tr>
                  <tr>
                    <td style="padding:0 0 24px 0;">
                      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="card-bg" style="border:1px solid #e5e7eb;border-radius:10px;background:#ffffff;">
                        <tr>
                          <td style="padding:18px 20px;">
                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
'''

        if not has_games:
            html += f'''
                              <tr>
                                <td style="padding:12px 0;text-align:center;">
                                  <div style="color:#9ca3af;font-size:14px;line-height:20px;font-family:'Red Hat Text',Arial,sans-serif;">
                                    {escape_html(empty_day_template.format(weekday=date_obj.strftime('%A')))}
                                  </div>
                                </td>
                              </tr>
'''
        else:
            if featured_games:
                html += f'''
                              <tr>
                                <td style="padding-bottom:8px;">
                                  <div style="font-size:11px;letter-spacing:.28em;color:#a11919;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;font-weight:600;">{spotlight_label}</div>
                                </td>
                              </tr>
'''
                for item in featured_games:
                    if isinstance(item, Event):
                        html += generate_featured_event_card_html(item, icon_base_url=icon_base_url)
                    else:
                        html += generate_featured_game_card_html(item, icon_base_url=icon_base_url)

            if other_games:
                label = schedule_label if not featured_games else also_on_schedule_label
                html += f'''
                              <tr>
                                <td style="padding:{'14px' if featured_games else '0'} 0 6px 0;">
                                  <div style="font-size:11px;letter-spacing:.22em;color:#6b7280;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;font-weight:500;">{label}</div>
                                </td>
                              </tr>
'''
                for item in other_games:
                    if isinstance(item, Event):
                        html += generate_other_event_list_item_html(item)
                    else:
                        html += generate_other_game_list_item_html(item)

        html += '''                            </table>
                          </td>
                        </tr>
                      </table>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>
'''

    # Call to Action and Footer
    html += f'''

          <!-- CALL TO ACTION -->
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="body-bg" style="background:#f5f5f5;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td style="padding:8px 0 28px 0;">
                      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="card-bg" style="border-radius:10px;border:1px solid #e5e7eb;background:#ffffff;overflow:hidden;">
                        <tr>
                          <td style="height:4px;background:#13cf97;font-size:1px;line-height:1px;">&nbsp;</td>
                        </tr>
                        <tr>
                          <td style="padding:24px 28px;">
                            <div style="font-size:11px;letter-spacing:.22em;color:#13cf97;text-transform:uppercase;font-family:'Red Hat Text',Arial,sans-serif;font-weight:600;">{cta_eyebrow}</div>
                            <div class="text-primary" style="margin:10px 0 8px 0;color:#041e42;font-family:'Crimson Pro',Georgia,'Times New Roman',serif;font-weight:700;font-size:22px;line-height:28px;">
                              {cta_title}
                            </div>
                            <p class="text-secondary" style="margin:0 0 16px 0;color:#4b5563;font-size:14px;line-height:22px;font-family:'Red Hat Text',Arial,sans-serif;">
                              {cta_text}
                            </p>
                            <table role="presentation" cellpadding="0" cellspacing="0">
                              <tr>
                                <td class="cta-button" style="border-radius:6px;background:#041e42;">
                                  <a href="https://www.kentdenver.org/athletics-wellness/schedules-and-scores" style="display:inline-block;padding:12px 24px;color:#ffffff;font-size:14px;font-weight:600;text-decoration:none;font-family:'Red Hat Text',Arial,sans-serif;" aria-label="View full schedules and scores on Kent Denver athletics page">View Full Schedule</a>
                                </td>
                              </tr>
                            </table>
                          </td>
                        </tr>
                      </table>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>

          <!-- FOOTER -->
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" class="footer-bg" style="background:#041e42;">
            <tr>
              <td>
                <table role="presentation" class="inner" align="center" width="720" cellpadding="0" cellspacing="0" style="width:92%;max-width:720px;margin:0 auto;">
                  <tr>
                    <td style="padding:24px 0 32px 0;">
                      <p style="margin:0 0 10px 0;color:#e2e8f0;font-size:13px;line-height:20px;font-family:'Red Hat Text',Arial,sans-serif;">
                        For complete schedules, directions, and updates, <a href="https://www.kentdenver.org/athletics-wellness/schedules-and-scores" style="color:#93c5fd;text-decoration:underline;" aria-label="Visit Kent Denver athletics page for schedules and scores">visit our athletics page</a>.
                      </p>
                      <p style="margin:0;color:#9ca3af;font-size:12px;line-height:18px;font-family:'Red Hat Text',Arial,sans-serif;">
                        — Student Leadership Media Team
                      </p>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>

        </td>
      </tr>
    </table>
  </body>
</html>'''

    return html

if __name__ == '__main__':
    main()
