# Web interface guidelines audit: demo/ui/index.html

Rules: `.claude/skills/web-design-guidelines/command.md` (pinned copy of the Vercel Web Interface Guidelines, commit 434b7f9). Page audited after the structure, navigation and design overhaul of 2026-11-21. Output in the skill's terse `file:line` format; line numbers are of the file as committed with this report.

## Findings fixed in this pass

demo/ui/index.html:21 - sticky bar on narrow screens could cover a focused element or an anchor target: added `scroll-padding-top`, and `scroll-margin-top` on sections, parts and the intro (lines 57, 81, 82)
demo/ui/index.html:118 - empty result boxes were `display: none`, so a screen reader may not announce what later fills them: collapsed to zero height instead, kept in the page
demo/ui/index.html:118 - the withdrawal result box showed empty before the first press: collapsed with `:has(#wd-lanes:empty)` until filled
demo/ui/index.html:13 - panel border colour 2.10:1 against white (needs 3:1 for a non-text boundary): `#6d8bc6`, 3.41:1 (`contrast.md`)
demo/ui/index.html:393 - role and purpose values were not marked `translate="no"`: fixed
demo/ui/index.html:181 - compact bar on phones had no safe-area padding: added `env(safe-area-inset-left/right)`
demo/ui/index.html:742 - destructive action without confirmation (the large-seed withdrawal erases one person's rows): `confirm()` in the click handler; `?run=withdraw:large` still runs directly, as a presenter's setup
demo/ui/index.html:231,263,286 - headings were h1, h2 (parts and sections), h3: now h1, h2 (part), h3 (section), h4 (result subsections)

## Checked and passing

demo/ui/index.html:201 - skip link to the main content
demo/ui/index.html:26 - `:focus-visible` outline 3 px on every control; no `outline: none` anywhere
demo/ui/index.html:298-311 - every select has a `<label for>`; `test_demo_page.py` checks every button and control has an accessible name
demo/ui/index.html:265-357 - result and status regions have `aria-live="polite"`
demo/ui/index.html:22,160 - `prefers-reduced-motion` honoured for smooth scrolling and the one animation (opacity and transform only); no `transition: all`
demo/ui/index.html:44,190 - current section marked with `aria-current` and a shape (bar), not colour alone; nav icons are `aria-hidden` beside visible labels
demo/ui/index.html:99,181 - `touch-action: manipulation`, tap highlight set, `overscroll-behavior-x: contain` on the phone bar
demo/ui/index.html:18,6 - `color-scheme` and `theme-color` set; selects have explicit background and colour
demo/ui/index.html:5 - viewport allows zoom (no `user-scalable=no`, no `maximum-scale`)
demo/ui/index.html - tabular numerals in tables and counts; `text-wrap: balance` on headings; ellipsis written as the single character
demo/ui/index.html - status badges carry an icon and a word (ACCEPTED, REFUSED, 0 rows, VALID, BROKEN), never colour alone
demo/ui/index.html - no images, no external fonts, scripts or stylesheets: `tests/unit/test_demo_page.py` fails on any external URL; tables sit in `.scroll` containers, no horizontal page scroll at 520 px
demo/ui/index.html - contrast: every text pair 4.5:1 or better, the two non-text boundaries 3:1 or better (`contrast.md`)
demo/ui/index.html - no text inputs, so no autocomplete, paste or spellcheck rules apply; no lists over 50 items

## Deliberate deviations

demo/ui/index.html (headings, buttons) - the guidelines ask for Title Case; the page uses sentence case, following the frontend-design skill's writing guidance. Applied consistently.
demo/ui/index.html:267 - the query time is shown as the server's ISO 8601 UTC instant, not localised with `Intl.DateTimeFormat`: it is a database-clock instant and is meant to be read as UTC.
demo/ui/index.html - measurement values use `toFixed` for fixed digits so they match the evidence files exactly; counts and percentages use `Intl.NumberFormat`.
demo/ui/index.html - server-supplied strings (explanations, plan text) are shown as received, without the typographic rules.

## Not checked by this audit

Visual quality, which needs a person: see the checklist in the report to the author. The audit was a read of the file against the rules plus a rendered check in headless Edge at 1400 px and 520 px (Edge's headless mode does not render below about 500 px).
