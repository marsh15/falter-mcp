---
name: Falter
description: The evidence report filed as a first-article inspection record, in two inks on form paper.
colors:
  paper: "#fcfdfe"
  field: "#f2f5f9"
  form-blue: "#1c4c8c"
  form-blue-soft: "#4e6b95"
  rule: "#d3dce8"
  ink: "#10141a"
  ink-2: "#47505b"
  ink-3: "#5f6873"
  ncr: "#b0261d"
  ncr-wash: "#fcebe8"
  ok: "#17663f"
  ok-wash: "#e5f2ea"
  warn: "#8a5400"
  warn-wash: "#fbf0dc"
  info: "#1c4c8c"
  info-wash: "#e8eef8"
  muted: "#5f6873"
  muted-wash: "#eef1f4"
  focus: "#1c4c8c"
  print-paper: "#ffffff"
  paper-dark: "#0c121c"
  field-dark: "#111a27"
  form-blue-dark: "#93b6e8"
  form-blue-soft-dark: "#86a1c7"
  rule-dark: "#223046"
  ink-dark: "#e8edf4"
  ink-2-dark: "#aab4c2"
  ink-3-dark: "#8f9aa9"
  ncr-dark: "#ff8f85"
  ncr-wash-dark: "#3a1715"
  ok-dark: "#6fd39f"
  ok-wash-dark: "#10291c"
  warn-dark: "#f1bb5c"
  warn-wash-dark: "#2f230f"
  info-dark: "#93b6e8"
  info-wash-dark: "#16233a"
  muted-dark: "#9aa4b2"
  muted-wash-dark: "#18212e"
  focus-dark: "#93b6e8"
typography:
  display:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "clamp(1.6rem, 1.2rem + 1.4vw, 2.25rem)"
    fontWeight: 650
    lineHeight: 1.2
    letterSpacing: "-0.022em"
  headline:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "1.25rem"
    fontWeight: 650
    lineHeight: 1.2
    letterSpacing: "-0.015em"
  title:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 650
    lineHeight: 1.2
  title-mono:
    fontFamily: "ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, Liberation Mono, monospace"
    fontSize: "0.9375rem"
    fontWeight: 650
    lineHeight: 1.2
  stamp:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "1.05rem"
    fontWeight: 700
    letterSpacing: "0.12em"
  numeral:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "1.25rem"
    fontWeight: 650
    fontFeature: "tnum"
  body:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.55
    fontFeature: "tnum"
  body-sm:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.55
  note:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.55
  label:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "0.6875rem"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "0.06em"
  data-mono:
    fontFamily: "ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, Liberation Mono, monospace"
    fontSize: "0.875em"
    fontWeight: 400
  evidence-mono:
    fontFamily: "ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, Liberation Mono, monospace"
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.6
  print-body:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "10.5pt"
    lineHeight: 1.55
rounded:
  none: "0"
  hairline: "1px"
  sm: "2px"
  md: "3px"
  balloon: "50%"
  pill: "999px"
spacing:
  hair: "1px"
  xs: "0.25rem"
  sm: "0.5rem"
  md: "0.75rem"
  lg: "1.25rem"
  xl: "1.75rem"
  section: "2.75rem"
  footer: "3.5rem"
  gutter: "clamp(1rem, 4vw, 3rem)"
  sheet-max: "74rem"
components:
  stamp-nonconforming:
    textColor: "{colors.ncr}"
    rounded: "{rounded.md}"
    padding: "0.7rem 1.1rem 0.75rem"
    typography: "{typography.stamp}"
    width: "13.5rem"
  stamp-conforming:
    textColor: "{colors.ok}"
    rounded: "{rounded.md}"
    padding: "0.7rem 1.1rem 0.75rem"
    typography: "{typography.stamp}"
    width: "13.5rem"
  stamp-incomplete:
    textColor: "{colors.warn}"
    rounded: "{rounded.md}"
    padding: "0.7rem 1.1rem 0.75rem"
    typography: "{typography.stamp}"
    width: "13.5rem"
  balloon:
    textColor: "{colors.form-blue}"
    rounded: "{rounded.balloon}"
    size: "1.75rem"
  balloon-hover:
    backgroundColor: "{colors.form-blue}"
    textColor: "{colors.paper}"
    rounded: "{rounded.balloon}"
    size: "1.75rem"
  balloon-hit:
    textColor: "{colors.ncr}"
    rounded: "{rounded.balloon}"
    size: "1.75rem"
  balloon-hit-hover:
    backgroundColor: "{colors.ncr}"
    textColor: "{colors.paper}"
    rounded: "{rounded.balloon}"
    size: "1.75rem"
  field-cell:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    padding: "0.5rem 0.9rem 0.6rem"
    typography: "{typography.data-mono}"
  corrective-action:
    backgroundColor: "{colors.field}"
    textColor: "{colors.ink}"
    padding: "0.6rem 0.85rem"
    rounded: "{rounded.none}"
  compare-panel:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    typography: "{typography.evidence-mono}"
    rounded: "{rounded.none}"
  compare-line-result-differing:
    backgroundColor: "{colors.ncr-wash}"
    textColor: "{colors.ink}"
    padding: "0 0.75rem"
  compare-line-requirement-differing:
    backgroundColor: "{colors.muted-wash}"
    textColor: "{colors.ink-2}"
    padding: "0 0.75rem"
  check-row:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    padding: "0.65rem 0"
    height: "3.25rem"
  check-row-hover:
    backgroundColor: "{colors.field}"
    textColor: "{colors.ink}"
  filter-box:
    backgroundColor: "{colors.paper}"
    rounded: "{rounded.sm}"
    size: "1rem"
  filter-box-checked:
    backgroundColor: "{colors.form-blue}"
    textColor: "{colors.paper}"
    rounded: "{rounded.sm}"
    size: "1rem"
  runhead-link:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.md}"
    padding: "0.35rem 0.6rem"
    typography: "{typography.note}"
    height: "2.25rem"
  runhead-link-hover:
    backgroundColor: "{colors.field}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
  evidence-block:
    backgroundColor: "{colors.field}"
    textColor: "{colors.ink}"
    padding: "0.75rem 0.9rem"
    typography: "{typography.evidence-mono}"
    rounded: "{rounded.none}"
---

# Design System: Falter

## Overview

**Creative North Star: "The First-Article Inspection Record"**

Every Falter run is filed as an inspection record, not displayed as a dashboard. The page is a sheet of form paper with two inks: the pre-printed furniture of the form (rules, field labels, balloon numbers, column heads, section rules) is printed in inspection blue, and everything the run actually recorded is written in black ink. Findings are nonconformance reports. Checks are numbered characteristics. Each one sets the requirement against the result and points back into the raw evidence it came from.

Two further inks exist and are rationed: a red nonconformance ink and a green conforming ink, plus an amber for incomplete and a slate for not-applicable. They appear only on drawn marks, stamps, balloons that were hit, severity bars, the tally strip and differing evidence lines. They never fill a panel. Status is always a drawn mark plus a word; the colour is the third, redundant channel.

Density is calm and record-like: one failing check and three hundred passing ones use the same row, the same rule and the same 3.25rem minimum height, and rows render lazily. Structure comes from 1px rules and a 1px-gap ruled grid, never from cards or shadows. In dark mode the paper becomes a blue-black field and the furniture a pale blue; the roles do not change. The page carries no script, no web fonts and no network requests, so every visual behaviour (filters, disclosure, linking, motion) is built from HTML and CSS alone.

**Key Characteristics:**
- Two inks: blue form furniture, black recorded data; signal inks only on marks and stamps.
- Status as a drawn mark (tick, cross, boxed cross, ring, slashed ring, diamond, dash, dot) plus its word.
- A double-ruled gate stamp at the head of the record, carrying the CI exit code.
- Balloon numbers on one left axis, linking each finding to its numbered check by anchor.
- Requirement against result side by side, with only the differing values marked.
- Square or nearly square corners; rules instead of cards; no shadows for depth.
- Script-free, system fonts only, strict CSP; every check's raw evidence one click away.

## Colors

A cool two-ink form palette (blue furniture, black data on near-white paper) with four rationed signal inks, each paired with a faint wash. Every text colour clears WCAG AA against both paper and field in both themes; the lowest is the label blue on field at 4.97:1.

### Primary
- **Inspection Blue** (form-blue; dark: form-blue-dark): the ink of the form itself. Section rules under every heading, the 2px rule under the title block and above the footer, the 1.5px column-head rule, balloon outlines and numbers, filter boxes, the brand word, the corrective-action left rule, "Recorded evidence" and back-link text, text selection, and the focus ring (focus is the same value).
- **Faded Form Blue** (form-blue-soft; dark: form-blue-soft-dark): the printed field labels only (small uppercase `label` type in the field strip, facts, compare headers, column heads, filter legend).

### Secondary
- **Nonconformance Red** (ncr / ncr-wash; dark variants): the fail and harness-error tone. Used on the cross and boxed-cross marks, the Nonconforming stamp, hit balloons, high and critical severity bars, the tally strip segment, the 2px left bar and wash on a differing result line, and the underline on a differing result value.
- **Conforming Green** (ok / ok-wash): the pass tone. The tick mark, the Conforming stamp, the integrity line when the bundle verifies, and the tally strip segment.

### Tertiary
- **Incomplete Amber** (warn / warn-wash): inconclusive and blocked outcomes, medium severity, and the Incomplete stamp (exit 2, no gate verdict).
- **Advisory Blue** (info / info-wash): advisory outcome and low severity. It deliberately shares the inspection blue value; the info wash is also the flash colour when a row or report is reached by anchor.
- **Not-Recorded Slate** (muted / muted-wash): unsupported and not-applicable outcomes. The muted wash also backs a differing requirement line.

### Neutral
- **Form Paper** (paper; dark: paper-dark, a blue-black): page ground, the field-strip cells, the compare panes and the sticky running head. Print forces pure white (print-paper).
- **Field Tint** (field): the faintest blue-grey fill, for hover on rows and nav links, the corrective-action box and raw-evidence blocks.
- **Hairline Rule** (rule): every 1px row rule, the ruled field strip and compare grid (drawn as a 1px gap over this colour), and the unlit severity bars.
- **Record Ink** (ink): all recorded values, headings, counts and the "Required" level.
- **Secondary Ink** (ink-2): messages, summaries, nav links, the requirement side of a diff.
- **Tertiary Ink** (ink-3): notes beside section headings, footer text, chevrons, "No" and "Not recorded" values.

### Named Rules
**The Two Inks Rule.** Blue is for what the form prints; black is for what the run wrote. If a piece of text was recorded by the run, it is ink, never blue.

**The Signal Ink Ration Rule.** Red, green, amber and slate appear only on marks, stamps, hit balloons, severity bars, the tally strip and differing evidence lines. A wash is never a card background; it only backs a single differing line (or the anchor flash).

**The Mark Before Colour Rule.** Every status shows a drawn mark and its word. Remove all colour and the record must still read correctly.

## Typography

**Display Font:** system-ui (with -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif)
**Body Font:** the same system sans stack
**Label/Mono Font:** ui-monospace (with SFMono-Regular, SF Mono, Menlo, Consolas, Liberation Mono, monospace)

**Character:** The platform's own sans, set tight and heavy (650) for headings, against a monospace that carries every recorded identifier and value. The pairing reads as a typed record on a printed form. Tabular numerals are on for the whole body so counts and durations align.

### Hierarchy
- **Display** (650, clamp(1.6rem, 1.2rem + 1.4vw, 2.25rem), 1.2, -0.022em): the target identity in the title block. Wraps anywhere; balanced.
- **Headline** (650, 1.25rem, 1.2, -0.015em): section heads (Findings, Checks, Tool coverage, Inspection conditions, Raw record), each followed on the same baseline by a 0.8125rem tertiary-ink note.
- **Title** (650, 0.9375rem): sub-heads in the conditions grid. The nonconformance report title uses the same size in monospace, because it is a check id.
- **Stamp** (bold, 1.05rem, 0.12em tracking, uppercase): the gate word only.
- **Numeral** (650, 1.25rem): tally counts.
- **Body** (400, 15px, 1.55): summaries and messages, max 62ch in the title block. Secondary text steps down to 0.875rem and notes to 0.8125rem.
- **Label** (600, 0.6875rem, 1.3, 0.06em, uppercase, faded form blue): printed field labels and column heads. These are the form's captions, always attached to a value.
- **Data mono** (0.875em): every recorded value in fields, facts and key/value tables. **Evidence mono** (0.8125rem / 1.6): compare panes and raw JSON.
- **Print** body drops to 10.5pt.

### Named Rules
**The Typed Value Rule.** Anything the run recorded (ids, run numbers, scopes, paths, fingerprints, JSON) is set in monospace; prose the report writes about it is set in the sans.

**The Caption Rule.** Uppercase tracked labels exist only as field captions directly attached to a value or column. They are never section eyebrows or decorative kickers.

## Layout

A single sheet, max 74rem, centred, with a fluid side gutter of clamp(1rem, 4vw, 3rem) and 4rem of bottom padding. A sticky running head (3rem minimum, paper background, hairline bottom rule, safe-area aware) carries the brand and jump links with counts; anchor targets are offset with scroll-padding-top 4.5rem (7.5rem when the head wraps on narrow screens).

The first viewport is a fixed sequence: the title block (identity left, stamp right, aligned to the bottom, 2px blue rule under both), the ruled field strip directly beneath with no top border, the tally line with its proportional strip, then the first nonconformance report. Sections are separated by 2.75rem and each opens with a heading over a 1px blue rule.

One left axis runs through the record: findings and check rows both use a 2.75rem balloon column, then content. The check table is a five-column grid (2.75rem balloon, flexible check, 5.5rem level, 9.5rem result, 1rem chevron) with a 0.75rem gap. Paired content (requirement/result, conditions) uses auto-fit grids with a minimum of min(18rem, 100%) and min(20rem, 100%), so it stacks on its own.

Spacing steps observed in use: 0.25, 0.5, 0.75, 1.25, 1.75, 2.75 and 3.5rem, with finer 0.35/0.45/0.6/0.9rem insets inside rows and labels.

**Breakpoint at 48rem.** The title block stacks and the stamp left-aligns; the brand subtitle hides; the running-head nav wraps to its own line with 2.75rem tap targets; column heads hide; each check row becomes a three-column grid (2.25rem balloon, content, result pinned top right) with the level moved under the message and the chevron hidden; row detail loses its left indent.

## Elevation & Depth

The system is flat. There are no drop shadows anywhere; depth is conveyed by rules, by the 1px-gap ruled grid, by the faint field tint on hover and in evidence blocks, and by a sticky head that sits on paper with a hairline under it. The only box-shadows are inset and structural: the stamp's second rule (an inset 3px paper ring then a 1px tone ring), and the 2px inset left bar on a differing result line.

### Shadow Vocabulary
- **Stamp double rule** (`box-shadow: inset 0 0 0 3px var(--paper), inset 0 0 0 4px currentColor`): draws the inner line of the double-ruled stamp inside its 2px border.
- **Differing line bar** (`box-shadow: inset 2px 0 var(--ncr)`): the left bar marking a result line that differs from the requirement.

### Named Rules
**The Ruled Not Raised Rule.** Separation is drawn with a rule, never lifted with a shadow. A new surface that needs a boundary gets a 1px rule or a 1px-gap grid.

## Shapes

Square or nearly square throughout. Panels, compare panes, evidence blocks, the corrective-action box and the field strip have no radius. Small interactive targets soften by 2 to 3px only: filter boxes and the focus ring at 2px, the stamp and nav links at 3px, tally and severity bar segments at 1px. The single round form is the balloon: a 1.75rem circle with a 1.5px blue outline (a pill when the number is wide), borrowed from the numbered characteristic balloons on an inspection drawing.

Drawn marks live on one 16px grid, stroked at 1.6 (2 in the stamp) with round caps and joins, unfilled except the dot. The disclosure chevron uses the same stroke and rotates 90 degrees when open.

## Components

### Gate Stamp
The verdict, drawn as a rubber stamp. Tone follows the CLI exit: Conforming (ok, exit 0), Nonconforming (ncr, exit 1), Incomplete (warn, exit 2). A 2px tone border with an inner 1px rule, 3px radius, minimum 13.5rem wide, centred: a mark and the uppercase gate word, then "Gate failed · CI exit 1" in 0.8125rem. It has `role="status"`. On narrow screens it drops below the title and aligns left.

### Field Strip
A ruled definition list of the run's header fields (run, scope, transport, protocol, recorded, duration, tools). Cells flex and wrap; the run id cell grows double. Built as a 1px gap over the rule colour, with no top border so it hangs from the title block's blue rule. Label above, monospace value below.

### Tally
Total count then one item per outcome present, each a mark, a 1.25rem ink numeral and a lowercase word in the outcome's tone. Under it a 6px strip of proportional segments (2px gaps, 1px radius, minimum 3px), decorative and hidden from assistive tech.

### Balloon
The characteristic number. Blue outline and number by default; a hit balloon (fail or harness error) switches to nonconformance red. When it is a link (finding to check) it fills on hover with paper-coloured text. Wide numbers become a pill.

### Nonconformance Report
One per finding: a hit balloon linking to `#c-N`, a monospace check-id title, the message, then a facts row of label/value pairs. Severity is shown as four rising bars (40/60/80/100% of 0.75rem) with as many lit in the tone as the level, plus the word. Then the requirement/result compare panel, the corrective action (field tint, 1px blue left rule, "Corrective action" label) and source, evidence, reproduce and fingerprint facts. Reached by anchor, it flashes the info wash over 1.8s.

### Requirement / Result Compare
Two panes in a ruled 1px-gap grid, each headed by a label ("Requirement · expected", "Result · observed · N differing lines"). Lines are evidence mono, max 24rem tall with internal scroll. A differing requirement line gets the muted wash with its differing values in ink, bold, dotted underline; a differing result line gets the ncr wash, a 2px red left bar, and its differing values in red, bold, solid 1px underline. Only the values that differ are marked, never the whole block.

### Check Row
A native `details` element per check: balloon, check id (mono, bold) and message, level (Required in ink bold, Optional in secondary ink), outcome (mark plus word in tone, word in ink) and a chevron. Hover tints the row with the field colour. Rows are `content-visibility: auto` with a 3.5rem intrinsic size so hundreds stay cheap. Failing checks start open. A row filed as a finding links back to its report instead of repeating the compare. Every row ends with a "Recorded evidence" disclosure holding the full JSON.

### Outcome Filters
Checkbox labels above the check table, one per outcome present, each a custom 1rem box (1.5px blue border, 2px radius, blue fill and paper tick when checked), the outcome's mark in tone, its name and count. They hide rows purely in CSS through `:has()` on the page root; there is no script. Minimum target height 2.5rem.

### Running Head
Sticky. The brand (a ruled-form mark, deliberately not an outcome mark, plus "Falter" in form blue, "Evidence record" in tertiary ink) and jump links with bold counts: Findings, Checks, Coverage, Unconfirmed, Conditions, Raw record. Links are 0.8125rem secondary ink, 3px radius, field tint on hover.

### Key/Value Tables and Coverage Table
Inspection conditions use two-column key/value lists with hairline rules under every pair; booleans read Yes (ink bold) or No (tertiary). The coverage table uses label-type column heads over a 1.5px blue rule and scrolls horizontally inside its own container.

### Motion
Motion is short and functional, all on one curve, `cubic-bezier(.2,0,0,1)`: 0.12s for filter checks, 0.15s for hover tints, 0.2s for chevron rotation, 0.22s for the height reveal of opened details (via `::details-content` and `interpolate-size`), 1.8s for the anchor-target flash, and smooth scrolling only when motion is allowed. Under `prefers-reduced-motion: reduce` every transition and animation is removed and disclosure is instant.

### Print
Print forces light colours and white paper at 10.5pt, hides the running head and filters, shows every row regardless of filter, expands every disclosure with full-height evidence, removes chevrons, and keeps headings with their content and rows, compares and report heads unbroken.

## Do's and Don'ts

### Do:
- **Do** draw every status as a mark plus its word (tick pass, cross fail, boxed cross harness error, ring inconclusive, slashed ring blocked, diamond advisory, dash unsupported, dot not applicable).
- **Do** print the form furniture (rules, labels, balloons, column heads) in inspection blue and the recorded values in black ink, monospace.
- **Do** separate with 1px rules and the 1px-gap ruled grid; use the 2px blue rule only under the title block and above the footer.
- **Do** keep every check's raw JSON evidence reachable in its own disclosure, and expanded in print.
- **Do** mark only the values that differ between requirement and result.
- **Do** build interaction from HTML and CSS only (details, anchors, `:has()` filters) under the strict CSP, with system font stacks.
- **Do** honour `prefers-reduced-motion` by removing transitions and animations outright.
- **Do** keep text contrast at or above WCAG AA against both paper and field, in both themes.

### Don't:
- **Don't** add script, web fonts, CDN assets, images fetched from the network or anything else the `default-src 'none'` policy would block.
- **Don't** convey status by colour alone, or fill a panel with a signal ink or wash.
- **Don't** build stat cards, status pills or soft drop shadows; this record is not a dashboard.
- **Don't** round panels; corners stay square, with at most 3px on small controls and the balloon as the only circle.
- **Don't** hide or summarise away raw evidence; a summary points into the record and never replaces it.
- **Don't** use the uppercase label style as a section eyebrow; it captions a field.
