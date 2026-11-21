# G4a acceptance numbers (hero and Withdrawal lifecycle story), 2026-11-21

Measured in headless Chrome driven over the DevTools protocol at a true 1440 px and 375 px viewport, all `<details>` closed, page loaded from the
branch `ui/part-c`. "Before" is `main` after Part A (the page as reviewed); "after" is this branch. Only the hero and the Withdrawal lifecycle
story are redone, so the other three stories still show the old layout and most of the page height.

| Check | Result |
|---|---|
| Visible words before the first control, per demo (target 25 or fewer) | Withdraw 21, Stale readers 21, Shredding a key 17, The past judged 18 |
| "What this shows" / "What to do" / "Try it" pill in the hero and the Withdrawal story | 0 and 0 and 0 (a test fails if one returns). The other stories still have them: 10, 8 and 8 on the page as a whole, to go at rollout |
| Icons used twice in the navigation for different items | none: six icons for six groups, none on demos (a test checks) |
| Page height, 1440 px, details closed | before 13,547 px, after 10,747 px |
| Page height, 375 px, details closed | before 22,451 px, after 18,417 px |
| Horizontal overflow at 375 px (scrollWidth against clientWidth) | before 393 against 375; after 375 against 375 |
| Fonts loaded (document.fonts) | Atkinson Hyperlegible 400 and 700, from `/fonts/`, no other host |
| Console errors, failed requests | none |
| `?run=withdraw,verifier:M1,ingest:tamper,audit,scale` | all five panels fill, no errors, the Withdraw tab is shown; `?run=withdraw:large` shows its defined message on the default seed (needs `make seed-large`) |
| Details survive reload | open, close and reload checked: stored as "1" and "0", reopened from storage on load; every access is in try/catch |
| Contrast (WCAG ratio) | ink on ground 16.1, muted on ground 6.9, teal on its tint 5.3, crimson on its tint 6.0, amber on its tint 5.4, white on button 15.0, focus ring on ground 6.2 (all above 4.5) |
| Keyboard | tabs are a tablist with arrow, Home and End keys; every `<summary>` and button is natively focusable; focus outline is 3 px |
| UI tests | `tests/unit/test_demo_page.py` 17 tests, `make test` unit suite 227 passed; ruff clean |

Screenshots (this folder): `g_hero_1440.png`, `g_wd_1440.png` (details closed), `g_wd_open_1440.png` (How it works open), and the same three at 375 px.
`before_part_a_*_fullpage.png` are the whole page before. Font source and licence: `demo/ui/fonts/NOTICE.md`.
