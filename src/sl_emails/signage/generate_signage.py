#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import date, datetime
from html import escape
import re
import sys
from typing import Dict, List

from sl_emails.config import SIGNAGE_OUTPUT_HTML, SIGNAGE_REFRESH_SECONDS
from sl_emails.domain.dates import iso_to_date
from sl_emails.domain.drive_times import DRIVE_TIME_ATTRIBUTION_HTML, drive_time_text, saved_drive_minutes
from sl_emails.domain.weekly import athletics_status
from sl_emails.domain.email_presets import (
    EMAIL_ARTS_MARKER_COLOR,
    EMAIL_DEFAULT_MARKER_COLOR,
    EMAIL_MARKER_COLORS,
)
from sl_emails.ingest.generate_games import (
    EMAIL_GROUND,
    EMAIL_INK,
    EMAIL_INK_MUTED,
    EMAIL_INK_SOFT,
    EMAIL_NUMERALS,
    EMAIL_RED,
    EMAIL_RULE,
    EMAIL_SANS,
    EMAIL_SERIF,
    KDS_PRIMARY_LOGO_URL,
)
from sl_emails.services.event_shapes import PosterEvent
from sl_emails.services.signage_ingest import fetch_signage_events

SCREEN_STYLES = f"""
:root {{
    --ground: {EMAIL_GROUND};
    --ink: {EMAIL_INK};
    --soft-ink: {EMAIL_INK_SOFT};
    --muted-ink: {EMAIL_INK_MUTED};
    --rule: {EMAIL_RULE};
    --red: {EMAIL_RED};
    --serif: {EMAIL_SERIF};
    --sans: {EMAIL_SANS};
    --numerals: {EMAIL_NUMERALS};
}}
""" + """
* {
    box-sizing: border-box;
    margin: 0;
    padding: 0;
}

body {
    width: 2500px;
    height: 1650px;
    overflow: hidden;
    background: var(--ground);
    color: var(--ink);
    font-family: var(--sans);
}

.screen {
    height: 100%;
    padding: 50px 56px;
}

.sheet {
    height: 100%;
    background: #fff;
    display: grid;
    grid-template-rows: auto minmax(0, 1fr);
}

.masthead {
    display: flex;
    align-items: center;
    gap: 54px;
    padding: 37px 76px 39px;
    border-bottom: 10px solid var(--red);
    background: var(--ink);
    color: #fff;
}

.masthead__logo {
    display: block;
    width: 154px;
    height: 134px;
    object-fit: contain;
}

.masthead h1 {
    font-family: var(--serif);
    font-size: 110px;
    font-weight: 600;
    line-height: .88;
    letter-spacing: -.022em;
}

.masthead p {
    margin-top: 14px;
    color: #c3ccda;
    font-size: 31px;
    font-weight: 600;
    line-height: 1.2;
}

.screen-main {
    display: grid;
    grid-template-columns: 355px minmax(0, 1fr);
    align-items: start;
    gap: 70px;
    padding: 70px 76px 28px;
    min-height: 0;
}

.date-rail,
.schedule {
    border-top: 6px solid var(--ink);
}

.schedule {
    align-self: stretch;
    min-height: 0;
}

.date-rail {
    padding-top: 30px;
}

.board-date {
    display: block;
}

.board-date__weekday {
    font-size: 39px;
    font-weight: 700;
    line-height: 1.1;
}

.board-date__day {
    display: block;
    margin: 2px 0 8px -9px;
    font-family: var(--numerals);
    font-size: 244px;
    font-weight: 600;
    font-variant-numeric: lining-nums;
    line-height: .84;
    letter-spacing: -.045em;
}

.board-date__month {
    font-size: 34px;
    font-weight: 600;
    line-height: 1.15;
}

.event-totals {
    margin-top: 62px;
}

.event-totals div {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    padding: 17px 0;
    border-top: 2px solid var(--rule);
    color: var(--soft-ink);
    font-size: 26px;
    line-height: 1.1;
}

.event-totals div:first-child {
    color: var(--ink);
    font-weight: 700;
}

.event-totals dd {
    color: var(--ink);
    font-size: 32px;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
}

.board-layout {
    --time-width: 171px;
    --title-size: 42px;
    --time-size: 35px;
    --detail-size: 29px;
    --meta-size: 23px;
    --row-space: 24px;
    --row-min-height: 236px;
    --copy-gap: 5px;
    --swatch-size: 13px;

    display: grid;
    grid-template-columns: repeat(var(--column-count), minmax(0, 1fr));
    column-gap: 54px;
}

.board-layout[data-density="spotlight"] {
    --time-width: 245px;
    --title-size: 70px;
    --time-size: 52px;
    --detail-size: 44px;
    --meta-size: 28px;
    --row-space: 47px;
    --row-min-height: 0px;
    --copy-gap: 10px;
    --swatch-size: 19px;
}

.board-layout[data-density="cozy"] {
    --time-width: 222px;
    --title-size: 55px;
    --time-size: 45px;
    --detail-size: 36px;
    --meta-size: 26px;
    --row-space: 28px;
    --row-min-height: 0px;
    --copy-gap: 7px;
    --swatch-size: 16px;
}

.board-layout[data-density="dense"] {
    --time-width: calc(114px * var(--event-scale));
    --title-size: calc(33px * var(--event-scale));
    --time-size: calc(26px * var(--event-scale));
    --detail-size: calc(24px * var(--event-scale));
    --meta-size: calc(19px * var(--event-scale));
    --row-space: calc(13px * var(--event-scale));
    --row-min-height: 0px;
    --copy-gap: calc(4px * var(--event-scale));
    --swatch-size: calc(12px * var(--event-scale));

    column-gap: 38px;
}

.event-row {
    display: grid;
    grid-template-columns: var(--time-width) minmax(0, 1fr);
    align-items: baseline;
    gap: 17px;
    min-height: var(--row-min-height);
    padding: var(--row-space) 0;
    border-bottom: 2px solid var(--rule);
    overflow-wrap: anywhere;
}

.event-row__time {
    font-size: var(--time-size);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    line-height: 1.12;
}

.event-row__title {
    position: relative;
    padding-left: calc(var(--swatch-size) + 13px);
    font-size: var(--title-size);
    font-weight: 700;
    line-height: 1.1;
}

.event-row__title::before {
    content: "";
    position: absolute;
    top: .42em;
    left: 0;
    width: var(--swatch-size);
    height: var(--swatch-size);
    background: var(--marker);
}

.event-row__details {
    padding-left: calc(var(--swatch-size) + 13px);
    margin-top: var(--copy-gap);
    color: var(--soft-ink);
    font-size: var(--detail-size);
    line-height: 1.14;
}

.event-row__venue {
    display: block;
    margin-top: var(--copy-gap);
}

.board-layout[data-density="dense"] .event-row__venue {
    display: inline;
}

.board-layout[data-density="dense"] .event-row__venue::before {
    content: " · ";
}

.event-row__meta {
    margin-top: var(--copy-gap);
    font-size: var(--meta-size);
    font-weight: 600;
    line-height: 1.2;
}

.event-row__meta span + span:not(.event-row__drive-time)::before {
    content: " · ";
    color: var(--muted-ink);
}

.event-row__drive-time {
    display: inline-block;
    padding: .12em .45em;
    color: #173b65;
    background: #eaf1fb;
    border: 1px solid #a9bdd7;
    border-radius: .24em;
    font-weight: 700;
    white-space: nowrap;
}

.event-row__mark {
    color: var(--red);
    font-weight: 700;
    letter-spacing: .05em;
    text-transform: uppercase;
}

.schedule-state {
    padding-top: 57px;
}

.schedule-state h2 {
    font-family: var(--serif);
    font-size: 106px;
    font-weight: 600;
    line-height: 1;
    letter-spacing: -.018em;
}

.schedule-state p {
    margin-top: 22px;
    max-width: 1100px;
    color: var(--soft-ink);
    font-size: 42px;
    line-height: 1.3;
}

.route-source {
    margin-top: 20px;
    color: var(--muted-ink);
    font-size: 22px;
    line-height: 1.2;
}

.route-source a {
    color: inherit;
}
"""

FIT_SCHEDULE_SCRIPT = """
<script>
    (() => {
        const board = document.querySelector(".board-layout");

        function fitSchedule() {
            const availableHeight = board.parentElement.clientHeight;
            const fits = () => board.getBoundingClientRect().height <= availableHeight;
            board.style.zoom = "";
            if (fits()) return;

            // Changing zoom also changes how much text fits on a line.
            let low = 0;
            let high = 1;
            while (high - low > 0.01) {
                const scale = (low + high) / 2;
                board.style.zoom = scale;
                if (fits()) low = scale;
                else high = scale;
            }
            board.style.zoom = low;
        }

        fitSchedule();
        if (document.fonts) document.fonts.ready.then(fitSchedule);
    })();
</script>
"""

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

def get_date_range(date_str=None):
    """Get date in the format needed for fetching

    Args:
        date_str: Optional date string in YYYY-MM-DD format. If None, uses today.
    """
    if date_str:
        # Validate and use provided date
        try:
            target_day = iso_to_date(date_str)
        except ValueError:
            print(f"❌ Invalid date format: {date_str}")
            print("   Please use YYYY-MM-DD format (e.g., 2025-11-08)")
            sys.exit(1)
    else:
        target_day = datetime.now().date()

    day_id = target_day.isoformat()
    return day_id, day_id, target_day

def fetch_events_for_date(date_str=None):
    """Fetch all games and events for the specified date

    Args:
        date_str: Optional date string in YYYY-MM-DD format. If None, uses today.
    """
    start_date, _end_date, target_day = get_date_range(date_str)

    print(f"🔍 Fetching events for {start_date} ({target_day.strftime('%A, %B %d, %Y')})...")

    all_events = fetch_signage_events(start_date)
    games = [event for event in all_events if event.source == "athletics"]
    arts_events = [event for event in all_events if event.source == "arts"]
    print(f"✅ Found {len(games)} sports games")
    print(f"✅ Found {len(arts_events)} arts events")
    print(f"📊 Total: {len(all_events)} events")

    return all_events, target_day

def categorize_events(events: List[PosterEvent]):
    """Categorize events into featured and regular."""
    featured = []
    regular = []

    for event in events:
        if event.priority >= 4 or event.source == "arts":
            featured.append(event)
        elif event.source == "athletics":
            if "varsity" in (event.team or "").lower():
                featured.append(event)
            else:
                regular.append(event)
        else:
            regular.append(event)

    return featured, regular


def source_counts(events: List[PosterEvent]) -> Dict[str, int]:
    counts = {"athletics": 0, "arts": 0, "custom": 0}
    for event in events:
        counts[event.source if event.source in counts else "custom"] += 1
    counts["total"] = len(events)
    return counts


def audience_label(audiences: list[str]) -> str:
    normalized = {str(audience or "").strip().lower() for audience in audiences if str(audience or "").strip()}
    if {"middle-school", "upper-school"}.issubset(normalized):
        return "All School"
    if "middle-school" in normalized:
        return "Middle School"
    if "upper-school" in normalized:
        return "Upper School"
    return ""


def source_label(event: PosterEvent) -> str:
    if event.source == "athletics":
        return "Athletics"
    if event.source == "arts":
        return "Arts"
    return "School Event"


def event_title(event: PosterEvent) -> str:
    if event.source == "athletics":
        return event.team or event.title or "Team Event"
    return event.title or "Untitled Event"


def event_summary(event: PosterEvent) -> str:
    if event.source == "athletics":
        if event.opponent:
            return f"vs. {event.opponent}"
        if event.subtitle:
            return event.subtitle
        return "Opponent TBA"
    if event.subtitle:
        return event.subtitle
    return event.category or "School Event"


def event_detail(event: PosterEvent) -> str:
    if event.source == "athletics":
        location = event.location or "Location TBA"
        if event.end_date and event.end_date > event.date:
            end = iso_to_date(event.end_date)
            return f"{location} · Through {end:%b} {end.day}"
        return location
    return event.location or "On Campus"


def event_totals_html(events: List[PosterEvent]) -> str:
    counts = source_counts(events)
    labels = {"athletics": "Athletics", "arts": "Arts", "custom": "School Events"}
    rows = [f"<div><dt>Total Events</dt><dd>{counts['total']}</dd></div>"]
    rows.extend(
        f"<div><dt>{label}</dt><dd>{counts[key]}</dd></div>"
        for key, label in labels.items()
        if counts[key]
    )
    return f'<dl class="event-totals">{"".join(rows)}</dl>'


def layout_plan(total_events: int) -> tuple[list[int], str]:
    if total_events <= 2:
        return [total_events], "spotlight"
    if total_events <= 4:
        return [total_events], "cozy"

    columns, density = (2, "compact") if total_events <= 8 else (3, "dense")
    per_column, remainder = divmod(total_events, columns)
    return [per_column + (i < remainder) for i in range(columns)], density


def event_marker(event: PosterEvent) -> str:
    if event.source == "arts":
        return EMAIL_ARTS_MARKER_COLOR
    if event.source == "athletics":
        for label in (event.metadata.get("sport"), event.category, event.team, event.title):
            sport = str(label or "").lower()
            for key, color in EMAIL_MARKER_COLORS.items():
                if key in sport:
                    return color
    elif HEX_COLOR_RE.fullmatch(event.accent or ""):
        return event.accent
    return EMAIL_DEFAULT_MARKER_COLOR


def _signage_drive_minutes(event: PosterEvent) -> int | None:
    if (
        event.source != "athletics"
        or (event.is_home and event.badge.upper() != "AWAY")
        or athletics_status(event.metadata.get("source_status"))
    ):
        return None
    return saved_drive_minutes(event.metadata, event.location)


def event_row_html(event: PosterEvent) -> str:
    title = event_title(event)
    summary = event_summary(event)
    detail = event_detail(event)
    category = event.category or source_label(event)
    audience = audience_label(event.audiences)
    status = athletics_status(event.metadata.get("source_status")) if event.source == "athletics" else ""
    event_time = "TBA" if status else (event.time or "TBA")

    meta = []
    if event.source == "athletics":
        away = (event.badge or "").strip().upper() == "AWAY" or not event.is_home
        mark = status or ("Away" if away else "Home")
        mark_style = ' class="event-row__mark"' if status or not away else ""
        meta.append(f"<span{mark_style}>{mark}</span>")
        if (minutes := _signage_drive_minutes(event)) is not None:
            meta.append(f'<span class="event-row__drive-time">{drive_time_text(minutes)}</span>')
    if category.casefold() != summary.casefold():
        meta.append(f"<span>{escape(category)}</span>")
    if audience and audience != "All School":
        meta.append(f"<span>{escape(audience)}</span>")
    meta_html = f'<p class="event-row__meta">{" ".join(meta)}</p>' if meta else ""

    return f"""
    <article class="event-row" style="--marker: {event_marker(event)};">
      <p class="event-row__time">{escape(event_time)}</p>
      <div>
        <h2 class="event-row__title">{escape(title)}</h2>
        <div class="event-row__details">
          <p>{escape(summary)} <span class="event-row__venue">{escape(detail)}</span></p>
          {meta_html}
        </div>
      </div>
    </article>
    """


def events_layout_html(events: List[PosterEvent], *, waiting: bool) -> str:
    if waiting:
        return """
        <section class="schedule-state">
          <h2>Waiting for today's events</h2>
          <p>This screen will refresh automatically.</p>
        </section>
        """
    if not events:
        return """
        <section class="schedule-state">
          <h2>No Events Today</h2>
          <p>Check back tomorrow for games, performances, and campus events.</p>
        </section>
        """

    featured, regular = categorize_events(events)
    ordered_events = featured + regular
    columns, density = layout_plan(len(ordered_events))
    column_count = len(columns)
    event_scale = min(1.0, 7 / columns[0])
    parts = [
        f'<section class="board-layout" aria-label="Schedule" data-density="{density}" '
        f'style="--column-count: {column_count}; --event-scale: {event_scale:.4f};">'
    ]
    cursor = 0
    for column_size in columns:
        column_events = ordered_events[cursor:cursor + column_size]
        cursor += column_size
        rows = "".join(event_row_html(event) for event in column_events)
        parts.append(f'<div class="board-column">{rows}</div>')
    parts.append("</section>")
    return "".join(parts)


def _coerce_display_date(target_date: date | datetime | str | None) -> datetime:
    if target_date is None:
        return datetime.now()
    if isinstance(target_date, str):
        return datetime.combine(iso_to_date(target_date), datetime.min.time())
    if isinstance(target_date, datetime):
        return target_date
    return datetime.combine(target_date, datetime.min.time())


def generate_signage_html(
    events: List[PosterEvent],
    target_date: date | datetime | str | None = None,
    *,
    auto_refresh: bool = False,
    waiting: bool = False,
) -> str:
    """Render the fixed-size daily board for the web route or standalone export."""
    target_date = _coerce_display_date(target_date)
    day_id = target_date.date().isoformat()
    date_display = target_date.strftime("%A, %B %d, %Y")
    date_weekday = target_date.strftime("%A")
    date_month = target_date.strftime("%B %Y")
    title = "Waiting for today's events" if waiting else f"Kent Denver Events - {date_display}"
    refresh_tag = f'<meta http-equiv="refresh" content="{SIGNAGE_REFRESH_SECONDS}">' if auto_refresh else ""
    totals_html = "" if waiting else event_totals_html(events)
    fit_script = FIT_SCHEDULE_SCRIPT if events and not waiting else ""
    drive_credits = (
        f'<p class="route-source">{DRIVE_TIME_ATTRIBUTION_HTML}</p>'
        if not waiting and any(_signage_drive_minutes(event) is not None for event in events)
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    {refresh_tag}
    <title>{title}</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Crimson+Pro:wght@600&amp;family=Red+Hat+Text:wght@400;600;700&amp;display=swap" rel="stylesheet">
    <style>
        {SCREEN_STYLES}
    </style>
</head>
<body>
    <div class="screen">
        <div class="sheet">
            <header class="masthead">
                <img src="{KDS_PRIMARY_LOGO_URL}" alt="" class="masthead__logo" width="154" height="134">
                <div>
                    <h1>Today's Events</h1>
                    <p>Kent Denver School</p>
                </div>
            </header>

            <main class="screen-main">
                <div class="date-rail">
                    <time class="board-date" datetime="{day_id}" aria-label="{date_display}">
                        <span class="board-date__weekday">{date_weekday}</span>
                        <span class="board-date__day">{target_date.day}</span>
                        <span class="board-date__month">{date_month}</span>
                    </time>
                    {totals_html}
                    {drive_credits}
                </div>
                <div class="schedule">
                    {events_layout_html(events, waiting=waiting)}
                </div>
            </main>

        </div>
    </div>
    {fit_script}
</body>
</html>"""


def main():
    """Main function to generate digital signage"""
    # Parse command-line arguments
    parser = argparse.ArgumentParser(
        description='Generate Kent Denver digital signage HTML',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  PYTHONPATH=src python3 -m sl_emails.signage.generate_signage
  PYTHONPATH=src python3 -m sl_emails.signage.generate_signage --date 2025-11-08
        '''
    )
    parser.add_argument(
        '--date',
        type=str,
        help='Date to generate signage for (YYYY-MM-DD format). Defaults to today.',
        metavar='YYYY-MM-DD'
    )

    args = parser.parse_args()

    print("🖥️  Kent Denver Digital Signage Generator")
    print("=" * 50)

    # Fetch events for the specified date
    events, target_date = fetch_events_for_date(args.date)

    # Generate HTML
    print("\n📝 Generating HTML...")
    html = generate_signage_html(events, target_date)

    # Save to the supported signage artifact path.
    output_path = SIGNAGE_OUTPUT_HTML
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(html)

    print(f"✅ Digital signage generated: {output_path}")
    print(f"📊 Displayed {len(events)} event(s)")
    print("\n🎉 Generation complete!")

if __name__ == '__main__':
    main()
