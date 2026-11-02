# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Kent Denver School families and students, split into two audiences: Middle School and Upper School. Each audience receives its own weekly email (Sunday afternoon, Mountain time) listing the coming week's games, performances, and school events. Readers scan it to decide what to attend, plan rides, and know where students will be. Most reading happens in a phone inbox; delivery is through Gmail (Google Apps Script), and recipients use Gmail, Apple Mail, and Outlook.

Staff and Student Leadership members are the secondary users: they review, edit, approve, and send each week from the `/emails` dashboard.

## Product Purpose

A reliable weekly bulletin of what is happening on and off campus, assembled by Student Leadership from the athletics schedule, the arts calendar, and approved event requests. Success: a reader can find any game's time and place in seconds, and the week's notable events are obvious without reading everything.

## Operating Context

- Events come from the Kent Denver athletics site scrape, the arts iCal feed, and staff-added custom events, stored as a Firestore weekly draft.
- Staff can override the heading, subject lines, an intro note, and per-audience copy fields; Gemini can draft that copy.
- HTML is rendered by `generate_html_email` in `src/sl_emails/ingest/generate_games.py` and sent by Apps Script via `GmailApp`.
- Every event for the audience must appear in the email; audiences with no events are not sent.

## Capabilities and Constraints

- Email-client safe HTML: table layout, inline styles, no SVG images, no reliance on web fonts (Gmail ignores them), Outlook (Word engine) fallbacks, under Gmail's ~102KB clipping limit.
- Source data is messy: times like "TBD" or "5:45PM", opponents that are really tournaments or playoff rounds ("CHSAA State Semifinals"), team names that already carry level ("Field Hockey - Varsity").
- Copy fields left blank must render nothing rather than stock filler (confirmed 2026-11-01).

## Brand Commitments

- Kent Denver School web colors: KDS Web Blue `#041e42` and KDS Web Red `#a11919` are primary; accents Blue `#0066ff`, Yellow `#f2b900`, Green `#13cf97`, Dark Gray `#373737`, Light Gray `#f8f8f8` are for drawing attention to specific elements.
- Type: Crimson Pro for headers, Red Hat Text for body.
- Logo: keep the white outline KD mark already used at the top of the emails (`KDS_PRIMARY_LOGO_URL`), not the brand-portal logo.
- Per-sport colors stay, but only as small markers retuned toward the brand accent palette (confirmed 2026-11-01).
- Voice: organized, informed, welcoming, grounded; a bulletin from Student Leadership, not marketing.

## Evidence on Hand

- Real schedule data from the athletics site and arts iCal feed (live scrape).
- Logo PNG at `KDS_PRIMARY_LOGO_URL`; sport/category icons exist only as SVG (`src/sl_emails/web/static/icons/`), which email clients do not render.
- No photography is supplied for emails.

## Product Principles

1. Every event is findable: day, time, team, opponent, place, home or away.
2. Hierarchy comes from the data (playoffs, home varsity games, performances), not from decoration.
3. Say only what is true and useful; no filler copy.
4. Render correctly in the weakest common client before polishing the strongest.
