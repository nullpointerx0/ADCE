# G4: acceptance numbers for the whole page, 2026-11-21

Branch `ui/part-c`. Measured in headless Chrome over the DevTools protocol at a true 1440 px and 375 px viewport with every `<details>` closed, on the
page served from this checkout and again on the page served from a clean clone of the branch (separate folder, compose project `adce_cleancheck4`).
"Before" is `main` after Part A, the page as reviewed.

| Check | Result |
|---|---|
| Words before the first control, every demo (target 25 or fewer) | withdraw 21, stale readers 21, shredding a key 17, the past judged 18, verifier 19, attacks 15, constraint probes 22, ask it yourself 23, data browser 22, signed ingestion 15, audit chain 22, overhead 24, people and purposes 24, status 16, measured results 18, attack matrix 17, scripted steps 0 (collapsed). Maximum 24. A unit test fails above 25 |
| "Try it", "What this shows", "What to do", the Evidence pill | 0, 0, 0, 0 anywhere in the page (a test asserts it) |
| Icons used twice for different items | none: six icons in the navigation, one per story, none on demos; the only icons elsewhere are the state badges (ok, zero, refused, stale, info), each with a fixed meaning |
| Page height, 1440 px, details closed | before 13,547 px; after 6,115 px (6,161 px on the clean clone) |
| Page height, 375 px, details closed | before 22,451 px; after 8,726 px (8,772 px on the clean clone) |
| Longest sections at 1440 px | Evidence 1,846 px (status table, key sentence, the 8 by 5 attack grid), Scale 1,759 px (the chart and the people-and-purposes result), Overview 834 px |
| Longest sections at 375 px | Evidence 3,205 px, Scale 1,771 px, Overview 1,245 px |
| Horizontal overflow (scrollWidth against clientWidth) | before 393 against 375 at phone width; after 1440 against 1440 and 375 against 375, nothing sticking out of the page |
| Console errors, failed requests | none on the local page and none on the clean clone, at either width |
| Fonts | Atkinson Hyperlegible 400 and 700 loaded from `/fonts/`; no other host contacted |
| Contrast (WCAG ratio) | ink on ground 16.1, muted on ground 6.9, teal on tint 5.3, crimson on tint 6.0, amber on tint 5.4, white on button 15.0, focus ring 6.2; all above 4.5 |
| Keyboard | tablists answer Arrow, Home and End (checked in Chrome, the URL follows); 19 `<details>` and all controls natively focusable; no tabindex above 0; focus outline 3 px; skip link present |
| `?run=withdraw,verifier:M1,ingest:tamper,audit,scale` | clean clone: all five demos fill, no errors, the right tab shown for each |
| `?run=withdraw:large` | on the default seed shows its defined message ("no active large-seed principal left; run `make seed-large`"), changes nothing |
| Links to a demo inside collapsed details (`#scripts`) | open it and scroll to it |
| Details state | open or closed is remembered across a reload (storage guarded); every collapsed fold holds Level 3 content only |
| Tests | `make test`: 885 passed on the branch (237 of them the unit suite, 33 of those the page); ruff clean |
| Web Interface Guidelines | re-run on the full page: `guidelines_audit.md` (five fixes made, three deviations stated) |

Clean-clone run of the branch (commit 673eea3; later commits are documents only): `make api-image-offline` 8 s, `docker compose up --wait` 8 s,
`make migrate` 4 s, `make demo` nine steps in 130 s exit 0, `make smoke-http` exit 0, `make verify` exit 0 (policies faithful, mutations, chain,
anchors, seal check), unit tests 237 passed, then the browser checks above on the clone's own page server. The clone's compose project and volumes were
removed afterwards; the working stack was stopped for the ports and restarted on the default seed.

Claim audit after the rollout: the page's Status table is checked by a test against the README; the README, `demo/README.md` and `demo/RUNSHEET.md` now
describe the regrouped page; no document claims a speed-up for the F1 join (EVALUATION.md says 13 to 14 percent faster on the large seed is unexplained and that no speed-up is claimed,
and the page's Scale details say the same). The `EXPLAIN (ANALYZE, BUFFERS)` comparison of the two join plans was not run in this pass, so the cause stays unexplained.
