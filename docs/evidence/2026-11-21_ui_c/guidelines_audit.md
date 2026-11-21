# Web Interface Guidelines audit of the full page, 2026-11-21

Rules: the pinned `.claude/skills/web-design-guidelines/command.md` (Vercel guidelines, commit 434b7f9), read before the check, no network. File:
`demo/ui/index.html`. Checked by reading, by grep for the anti-patterns, and in headless Chrome at 1440 px and 375 px.

Fixed during this audit (each was a finding):

- `demo/ui/index.html`: stories, `#apps` and the details that links point to had no `scroll-margin-top`: added.
- Critical fonts were not preloaded: two `<link rel="preload" as="font" crossorigin>` for the 400 and 700 files, with `font-display: swap` already set.
- Tab state was not in the URL: choosing a tab, or Arrow, Home and End on it, now sets the hash (`replaceState`), so a tab can be deep-linked and
  `?run=` and `#id` links open the right tab.
- The segmented control (attacks, SQL mode) had no hover state: added.
- Prose apostrophes were straight: typographic apostrophes in the page's HTML text (not in code, SQL or script strings).
- Icon-only buttons: the navigation toggles carry `aria-label`; no other icon-only buttons.

Passes:

- Accessibility: every control has a label (tests assert it); decorative icons are `aria-hidden`; async results sit in `aria-live="polite"` regions;
  a skip link to `#top`; headings run h1, h2, h3 without a gap; native `<button>` and `<a>` for actions and navigation (no clickable div or span); tabs
  are a tablist with roving tabindex and Arrow, Home and End keys (checked by dispatching the keys in Chrome); 19 `<details>` are natively
  focusable; no tabindex above 0.
- Focus: `:focus-visible` outline 3 px; no `outline: none`; the sticky phone bar is allowed for by `scroll-padding-top`.
- Forms: radios and checkboxes share one hit target with their label (the input overlays the label); `autocomplete="off"` and `spellcheck="false"` on the
  SQL box; no blocked paste; the Apply for real mode and Reset ask for confirmation first.
- Animation: `prefers-reduced-motion` honoured; no `transition: all`; the one entrance animation is opacity and transform only.
- Typography: `…` for loading states; `font-variant-numeric: tabular-nums` on tables and numbers; `text-wrap: balance` on headings.
- Content handling: flex and grid children use `min-width: 0`; empty results collapse; long tables are limited to five rows with a Show all control;
  wide content (policy text, tables, the chart) scrolls inside its own box, and the page itself does not scroll sideways at 375 px.
- Images: none (the chart is inline SVG with `role="img"`, a title and a description; the values are in a table behind How it works).
- Performance: no layout reads in rendering code; no list over 50 rendered items.
- Touch: `touch-action: manipulation`, an explicit tap highlight, `overscroll-behavior-x: contain` on the phone bar, safe-area padding.
- Theming: `color-scheme: light`, `theme-color` equals the page background, native selects have explicit colours.
- Locale: numbers through `Intl.NumberFormat` or `toLocaleString`; code tokens and identifiers carry `translate="no"`.
- Anti-patterns: no `user-scalable=no`, no `onPaste`, no inline event handlers, no autoFocus, no gesture-only action.

Not applied, with the reason:

- Title Case for headings and buttons: the page uses sentence case, which the project's own design brief asks for; the generic guideline gives way.
- Apostrophes inside strings that the script builds (for example in generated result text) are still straight.
- Dark mode is not offered; the page declares `color-scheme: light`.

Contrast (WCAG ratio, computed): ink on ground 16.1, muted on ground 6.9, teal on its tint 5.3, crimson on its tint 6.0, amber on its tint 5.4, white on the
ink button 15.0, focus ring on ground 6.2. The lowest is 5.3, above the 4.5 AA minimum for text.
