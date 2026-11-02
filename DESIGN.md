---
name: Kent Denver Weekly Email
description: The athletic department's pocket season card, unfolded into one week. Two inks on white card stock.
colors:
  kds-navy: "#041e42"
  ink-soft: "#3d4f6e"
  ink-muted: "#5a6a85"
  hairline: "#d5dbe4"
  kds-red: "#a11919"
  ground: "#eceff3"
  card-stock: "#ffffff"
  masthead-subline: "#c3ccda"
  swatch-green: "#13cf97"
  swatch-blue: "#0066ff"
  swatch-yellow: "#f2b900"
  swatch-deep-green: "#0b8a64"
  swatch-sky: "#66a3ff"
  swatch-slate: "#8a9bb5"
  swatch-dark-gray: "#373737"
  swatch-arts-navy: "#0c3a6b"
  dark-ground: "#0a1220"
  dark-card: "#111c2e"
  dark-ink: "#eef2f8"
  dark-ink-soft: "#aebbd0"
  dark-hairline: "#2a3a55"
  dark-heavy-rule: "#c9d3e2"
  dark-home: "#ff8c8c"
  dark-swatch-outline: "#6d7f9e"
typography:
  display:
    fontFamily: "'Crimson Pro', Georgia, 'Times New Roman', serif"
    fontSize: "30px"
    fontWeight: 600
    lineHeight: "33px"
  display-phone:
    fontFamily: "'Crimson Pro', Georgia, 'Times New Roman', serif"
    fontSize: "26px"
    fontWeight: 600
    lineHeight: "29px"
  headline:
    fontFamily: "'Crimson Pro', Georgia, 'Times New Roman', serif"
    fontSize: "22px"
    fontWeight: 600
    lineHeight: "27px"
  numeral:
    fontFamily: "'Crimson Pro', 'Times New Roman', Times, serif"
    fontSize: "40px"
    fontWeight: 600
    lineHeight: "42px"
    fontFeature: "lnum"
  numeral-phone:
    fontFamily: "'Crimson Pro', 'Times New Roman', Times, serif"
    fontSize: "34px"
    fontWeight: 600
    lineHeight: "36px"
    fontFeature: "lnum"
  body-lead:
    fontFamily: "'Red Hat Text', 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: "24px"
  title:
    fontFamily: "'Red Hat Text', 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: "21px"
  body:
    fontFamily: "'Red Hat Text', 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
  time:
    fontFamily: "'Red Hat Text', 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: "20px"
    fontFeature: "tnum"
  label:
    fontFamily: "'Red Hat Text', 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "13px"
    fontWeight: 600
    lineHeight: "16px"
  home-mark:
    fontFamily: "'Red Hat Text', 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "11px"
    fontWeight: 700
    letterSpacing: "0.06em"
  footnote:
    fontFamily: "'Red Hat Text', 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "20px"
rounded:
  none: "0px"
spacing:
  row: "11px"
  highlight-row: "10px"
  gutter-mobile: "20px"
  block-day: "22px"
  block-lead: "24px"
  gutter: "28px"
  block-section: "32px"
  block-major: "36px"
components:
  masthead:
    backgroundColor: "{colors.kds-navy}"
    textColor: "{colors.card-stock}"
    typography: "{typography.display}"
    padding: "26px 28px 24px 28px"
  masthead-rule:
    backgroundColor: "{colors.kds-red}"
    height: "4px"
  card:
    backgroundColor: "{colors.card-stock}"
    textColor: "{colors.kds-navy}"
    rounded: "{rounded.none}"
    width: "600px"
  section-heading:
    textColor: "{colors.kds-navy}"
    typography: "{typography.headline}"
  day-column:
    textColor: "{colors.kds-navy}"
    typography: "{typography.numeral}"
    width: "64px"
  time-cell:
    textColor: "{colors.kds-navy}"
    typography: "{typography.time}"
    width: "78px"
    padding: "11px 10px 11px 0"
  schedule-row:
    textColor: "{colors.kds-navy}"
    typography: "{typography.title}"
    padding: "11px 0"
  schedule-row-detail:
    textColor: "{colors.ink-soft}"
    typography: "{typography.body}"
  highlight-row:
    textColor: "{colors.kds-navy}"
    typography: "{typography.title}"
    padding: "10px 0"
  home-mark:
    textColor: "{colors.kds-red}"
    typography: "{typography.home-mark}"
  sport-swatch:
    size: "8px"
    rounded: "{rounded.none}"
  footer:
    textColor: "{colors.ink-muted}"
    typography: "{typography.footnote}"
    padding: "16px 0 0 0"
---

# Design System: Kent Denver Weekly Email

Scope: this system covers the weekly sports and arts HTML email only (`generate_html_email` in `src/sl_emails/ingest/generate_games.py`, Middle School and Upper School editions, swatch colors in `src/sl_emails/domain/email_presets.py`). The `/emails` admin dashboard, the `/signage` page, and the `/request` form carry older, separate styles and are not part of this world; do not derive them from this file or this file from them. The legacy `SPORT_CONFIG` icon/border colors in `email_presets.py` serve those other surfaces, not the email.

## Overview

**Creative North Star: "The Pocket Season Card"**

The email reads like the folded schedule card an athletic department hands out at the gate, opened to a single week. Two inks print on white card stock: KDS navy carries every word, rule, and numeral; KDS red appears only as the masthead rule and the HOME mark. Hierarchy comes from the data and from rules, not from boxes: one heavy navy rule opens each block, navy-tinted hairlines separate rows, and each day's date stands as a big serif numeral in a left column beside its ruled timetable.

Density is a timetable's density: every event for the audience is listed, two lines per row (who, then against whom and where), with tabular times in a fixed column. A short "Worth the trip" list of up to four events sits above the full schedule, as single run-on lines under the same heavy rule. Copy fields staff leave blank render nothing.

The world is built inside email-client constraints, and those constraints are part of the system: table layout and inline styles, no SVG, a 600px card, a 620px phone breakpoint, Outlook (MSO) overrides, dark-mode color classes, and Georgia / Times New Roman / Arial fallbacks that must look intended because Gmail ignores the web fonts.

**Key Characteristics:**
- Two inks (navy for everything, red only for HOME and the masthead rule) on white card stock over a pale gray ground.
- Ruled, not boxed: a 2px navy rule opens each block; 1px hairlines separate rows; no nested cards, chips, or pills.
- Crimson Pro for headings and lining date numerals; Red Hat Text for rows, with tabular times.
- Sport identity only as an 8px square swatch before the team name.
- Square corners everywhere; no shadows.
- Every fallback stack (Gmail, Outlook, Apple Mail dark) is designed, not tolerated.

## Colors

Two brand inks on white, with the brand accent palette reduced to tiny sport swatches.

### Primary
- **KDS Navy** (kds-navy): the single ink. Masthead band background, all headings, team names, times, date numerals, link text, and every heavy block rule. Also the card's base text color.

### Secondary
- **KDS Red** (kds-red): reserved. Appears only as the 4px masthead rule and the HOME mark beside a home game. Nothing else may be red.

### Tertiary
- **Sport Swatches** (swatch-green soccer, swatch-blue field hockey/lacrosse, swatch-yellow volleyball/basketball, swatch-deep-green golf, swatch-sky tennis/swimming, swatch-slate cross country/track/ice hockey and the default, swatch-dark-gray football/baseball, swatch-arts-navy performances): brand accents and their tints/shades, used only as the 8px swatch. Sports sharing a color play in different seasons, so a week's sports stay distinguishable. Non-performance school events take the slate default.

### Neutral
- **Soft Ink** (ink-soft): second line of every row (matchup, occasion, venue), the summary line, intro and closing body copy.
- **Muted Ink** (ink-muted): event descriptions, empty-day lines and their dimmed day numeral, and the footer.
- **Navy Hairline** (hairline): 1px rules between rows and above the footer.
- **Card Stock** (card-stock): the 600px card surface; also the masthead title color.
- **Gate Gray** (ground): the page ground around the card.
- **Masthead Subline** (masthead-subline): division and date line under the masthead title, on navy.
- **Dark-mode set** (dark-ground, dark-card, dark-ink, dark-ink-soft, dark-hairline, dark-heavy-rule, dark-home): swapped in by `prefers-color-scheme: dark` through the classes below. The masthead band stays navy and the red rule stays red.

### Named Rules
**The Two Inks Rule.** Navy prints everything; red prints only the masthead rule and HOME. If a new element wants red, it is wrong.

**The Swatch-Only Rule.** Sport color never tints text, rules, backgrounds, or borders. It lives in one 8px square before the team name, and Outlook hides it (`mso-hide:all`) rather than render it badly.

**The Dark Class Rule.** Every colored inline style carries its dark-mode class: `i` (primary ink), `i2` (soft/muted ink), `r` (hairline rows), `k` (heavy rules), `h` (HOME), `sw` (swatch, gains a 1px outline), `bg` / `card` (surfaces). An inline color without its class breaks Apple Mail dark mode.

## Typography

**Display Font:** Crimson Pro 600 (with Georgia, then Times New Roman)
**Numeral Font:** Crimson Pro 600 (with Times New Roman, then Times)
**Body Font:** Red Hat Text 400/600/700 (with Helvetica Neue, Helvetica, Arial)

**Character:** A sturdy bookish serif for the masthead, section heads, and date numerals against a clear humanist sans for the timetable; the pairing reads as a printed program, not a web app.

### Hierarchy
- **Display** (600, 30px/33px; 26px/29px under 620px): masthead title only, white on navy. The last two words are bound with `white-space:nowrap` so it never ends on a lone word.
- **Headline** (600, 22px/27px): section headings ("Worth the trip", "Full schedule", staff intro and closing titles).
- **Numeral** (600, 40px/42px; 34px/36px under 620px, lining figures): the day's date in the left column.
- **Body lead** (400, 16px/24px): the one-line week summary, with the count in bold.
- **Title** (600 name + 400 level, 15px/21px): the first line of a schedule row and the run-on highlight line (22px leading there).
- **Body** (400, 14px/20px): row detail line in soft ink; descriptions and "More details" links drop to 13px/19px.
- **Time** (600, 14px/20px, tabular figures, no wrap): the time column and highlight lead-ins.
- **Label** (600, 13px/16px): weekday abbreviation above the numeral, and the month when a week crosses months.
- **HOME mark** (700, 11px, 0.06em tracking, uppercase): the one status mark, in red.
- **Footnote** (400, 13px/20px): footer in muted ink.

### Named Rules
**The Lining Numerals Rule.** Date numerals fall back to Times New Roman, not Georgia, because Georgia's figures are old-style. Keep the separate numeral stack.

**The Designed Fallback Rule.** Gmail strips the web fonts, so Georgia headings and Arial rows are what most readers see. Judge every change in the fallback render first. Outlook is forced explicitly: Arial for text, Georgia for h1/h2, Times New Roman for numerals, `mso-line-height-rule: exactly`.

**The No-Orphan Rule.** Names, places, and levels break only between ` · ` parts: short detail parts (28 characters or fewer) are bound with no-break spaces, a level's last two words stay together, and HOME stays glued to the word before it.

## Layout

A single centered card, 600px max wide (an MSO ghost table fixes 600px for Outlook), on the gate-gray ground with 28px above and below. Every block is a full-width table row with 28px side gutters, dropping to 20px and losing the outer padding under the 620px breakpoint.

The page runs top to bottom: navy masthead band (64px logo cell at 64 by 56, title and subline beside it), 4px red rule, summary line (24px top), optional staff intro (28px), "Worth the trip" heading (32px) and its ruled list (10px), "Full schedule" heading (36px), then one ruled block per weekday (12px for the first after a heading, 22px between days), optional closing block (36px), and the footer (36px top, 32px bottom).

Each day block is two columns: a 64px day column (52px on phones) holding weekday, numeral, and optional month, and a timetable whose rows are a 78px time cell (70px on phones) plus the event cell. Rows pad 11px top and bottom; highlight rows pad 10px. Weekdays without events still appear, with a muted numeral and a "No events on {weekday}." line. Repeat showings of one performance fold into a single row with stacked times.

Budget: the rendered email must stay under Gmail's ~102KB clipping limit (sample renders: 29KB busy week, 20KB playoff week). Keep markup lean; no per-row style blocks beyond what the row needs.

## Elevation & Depth

Flat. There are no shadows anywhere; depth is the contrast between the navy masthead band, the white card, and the gray ground, plus the weight of rules (2px navy to open a block, 1px hairline between rows).

### Named Rules
**The Ruled Not Boxed Rule.** Structure comes from horizontal rules alone. No borders around rows, no boxes inside the card, no background fills on rows or sections.

## Shapes

Square corners throughout (0px): the card, the masthead band, the swatch. Rules are full-width horizontals only; the only vertical structure is the alignment of the day and time columns. The single image is the white outline KD mark PNG in the masthead.

## Components

### Masthead
Navy band, 26px top / 24px bottom padding. White outline KD logo (64 by 56) left, Display title beside it in white, subline below in masthead-subline joining division and date range with ` · `. Followed immediately by the 4px red rule, built as a filled table cell (`font-size:0; line-height:0`) so every client draws it.

### Ruled Block
The container for highlights, each day, and the closing note: a 2px navy top rule (class `k`) over a full-width table. Rows inside separate with 1px hairlines (class `r`); the last row of a day has no rule below it.

### Day Column
Weekday label, then the Numeral, then the month label only when the week crosses into a new month. Empty days render the same column in muted ink.

### Schedule Row
- **Time cell:** 78px, Time style, tabular, no wrap; multiple showings stack with line breaks.
- **Event cell, line one:** sport swatch, team name in 600 weight, level in 400, then HOME if home.
- **Event cell, line two:** soft-ink detail joining matchup, occasion, and venue with ` · `. Games use schedule-card grammar: "vs. Opponent" at home or neutral sites with the venue; "at Opponent" on the opponent's campus with the venue implied. Unknown places read "Location TBA".
- **Optional:** description (13px muted) and an underlined bold "More details" link, only when staff provided them.

### Highlight Row ("Worth the trip")
One run-on line per event: bold day and time lead (or a day range for a multi-night show or multi-day tournament), two non-breaking spaces, team or title in bold (Varsity omitted), matchup and occasion (plus a named occasion such as "Senior Night" from the staff description), venue in soft ink, HOME if home. Up to four entries, only for weeks with five or more events; a week can show one, or none, when few events clear the bar. Entries are chosen by `highlight_score` in `generate_games.py`: CHSAA rounds, Colorado Academy, hosted tournaments, homecoming weekend, and evening or weekend shows score highest, with one entry per team or show.

### HOME Mark
Red, 11px, 700, 0.06em tracking, uppercase, preceded by two no-break spaces. Lightens to dark-home in dark mode. It is the schedule card's own status convention and the only red text in the email.

### Sport Swatch
An inline 8px square of swatch color before the team name, 7px right margin, vertically centered. Gains a 1px slate outline in dark mode; hidden in Outlook.

### Staff Copy Blocks
Intro and closing blocks render only when their fields are filled. Titles use Headline; body is 15px/23px soft ink. A "Note:" or closing lead is a bold run-in sentence in navy ink at the start of the paragraph, never a separate label line. The closing block sits under its own 2px navy rule.

### Footer
Hairline rule, then a 13px muted footnote: schedules can change, an underlined navy link to the athletics site, and "Student Leadership Media Team".

## Do's and Don'ts

### Do:
- **Do** keep everything in tables with inline styles, with the 600px MSO ghost table and the 620px breakpoint overrides (`px`, `h1`, `dc`, `tc`, `num`).
- **Do** pair every inline color with its dark-mode class (`i`, `i2`, `r`, `k`, `h`, `sw`, `bg`, `card`).
- **Do** check the Gmail fallback render (Georgia, Times New Roman, Arial) before the web-font render.
- **Do** open each block with a 2px navy rule and separate rows with 1px hairlines.
- **Do** show sport identity only with the 8px swatch, choosing from the brand-accent swatch set in `EMAIL_MARKER_COLORS`.
- **Do** list every event and every weekday, folding repeat showings into one row.
- **Do** keep the rendered HTML well under Gmail's ~102KB clip.

### Don't:
- **Don't** use red for anything but the masthead rule and the HOME mark.
- **Don't** put boxes inside the card: no row cards, stat chips, pills, or background-filled sections.
- **Don't** add tracked-caps section labels or eyebrows above headings; HOME is the only tracked-caps text.
- **Don't** use SVG or icon images; Gmail and Outlook do not render them. The KD logo PNG is the only image.
- **Don't** render stock filler when a staff copy field is blank.
- **Don't** add shadows or rounded corners.
