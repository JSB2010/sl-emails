---
version: 1
slug: "src-sl-emails-ingest-generate-games-py"
primary_target: "src/sl_emails/ingest/generate_games.py"
related_targets: ["src/sl_emails/services/weekly_outputs.py"]
---

# Weekly sports & arts email

Scope: the HTML email rendered by `generate_html_email` (Middle School and Upper School editions). Visitor mode: Read. The reader's question: what is happening this week, when, where, and is it at home?

Audience and job: Kent Denver families and students, mostly on phones in Gmail or Apple Mail, deciding what to attend and planning rides. Every event for the audience must appear. Staff copy fields render only when filled in. Constraints: email-safe tables and inline styles, no SVG, Georgia/Times/Arial fallbacks must look intended, under Gmail's ~102KB clip.

## Direction contract

THESIS: The athletic department's pocket season card, unfolded into one week. Refuses the card-grid-with-pills template: no boxes inside boxes, no stat chips, no tracked-caps labels, no rotating filler.

OWN-WORLD: Two inks on white card stock: KDS navy for everything, KDS red only for HOME and the masthead rule. Hairline navy-tinted rules, one heavy navy rule opening each block. Crimson Pro headings and date numerals (lining), Red Hat Text rows with tabular times. Sport color appears only as an 8px square swatch.

STORY: The reader sees the week's size and where it happens, spots the two to four events worth the trip, then finds any game by day in seconds: time, team, vs./at opponent, place.

FIRST VIEWPORT: Navy masthead band with the white KD mark left and "This Week at Kent Denver" beside it, division and dates below the title; 4px red rule. One factual summary line. "Worth the trip" list under a 2px navy rule. Then the first day: weekday over a big numeral at left, ruled rows at right.

FORM: Pocket schedule card, position 1 of 7 on the grounded list (chosen by the user as Impeccable's pick). seed:c329d76c11ad7c8d

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Unresolved

- Which week types beyond the two sample weeks (busy regular season, playoff week) need visual checks.
