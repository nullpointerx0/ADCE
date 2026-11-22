# Scale chart readability, 2026-11-22

Branch `ui/scale-chart-readability`, on top of `ui/scale-chart` (`b740282`). One file changed (`demo/ui/index.html`) plus its tests. Measured in headless Chrome over the DevTools protocol at a true
1440 px and 375 px viewport; screenshots `readability_1440.png` and `readability_375.png`.

## What changed
1. Labels sit directly beside their own point, with no leader lines (there is no leader code left). The query's name is at the end of its line, at the right of the large-seed point, with that
   point's ratio and times under it. The default-seed point of a line is labelled on its left. The two queries that read the same rows on both seeds (one row by key, one account's rows) have no line:
   each has a block to the right of its two points, with the name above and one entry per seed. On a phone the per-point times are dropped from the chart, as asked: each point is a letter and
   its ratio (A one row by key, B one account's rows, C three tables joined, D every row aggregated), with the large-seed labels in a right margin.
2. Under the chart, on both widths, a table: query by seed, with rows read, median without (ms), median with (ms) and ratio, taken from the same recorded fields as the chart; a missing value reads
   "not recorded". Four rows, so no "Show all". On a phone it scrolls sideways inside its own box. The earlier table behind How it works is replaced by this one; How it works keeps the sources.
3. The note under the chart says the chart shows the shape and the table is the precise version.

## Checks
| Check | 1440 px | 375 px |
|---|---|---|
| Overlapping text items in the chart | none | none |
| Text outside the drawing | none | none |
| A label sitting on a query line (60 samples along each line against every label box) | none | none |
| Leader lines | 0 | 0 |
| Smallest chart text | 12 px | 13 px |
| Table | 4 rows, 9 columns, every cell equal to the recorded value formatted the same way | the same |
| One value and another blanked in the loaded data | chart says "times not recorded" twice, table "not recorded" twice, text description twice | table "not recorded" twice (no times on the phone chart), description twice |
| Page scrollWidth against clientWidth | 1440 against 1440 | 375 against 375 |
| Console errors, failed requests | none | none |

`tests/unit/test_demo_page.py`: 239 passed, including tests that there is no leader code, that the name is at the right end of its line, and that the table carries the four columns from the recorded fields.

## Last fixes (same branch)
1. The glyphs in labels are gone: a label now reads "large 1.1x  0.463→0.517 ms" and "default 13.7x  1.20→16.5 ms". On a phone the entries of the two one-row queries read "large A 1.1x" and
   "default A 1.0x"; the other points there stay a letter and a ratio.
2. Default-seed circles are visible where they sit on the large-seed squares near 1x: the squares are drawn first and a little larger (14 px), the circles (radius 4.5) on top, so each circle is inside its square.
3. The collision between "0.873 ms" and "4.2x" is gone. The default-seed label of the join point now sits beneath its point (to its right on a phone), the aggregate's above-left. The overlap test was made stricter:
   no two text items may come within 3 px sideways while overlapping vertically; both widths pass it, with no clipped text, no label on a query line and no leader lines.
4. The table under the chart (query by seed: rows read, without, with, ratio) exists on both widths: 4 rows, 9 columns, every cell equal to the recorded value formatted the same way (checked in the page);
   a blanked value shows "times not recorded" on the chart and "not recorded" in the table.

Tests: 240 unit tests pass, including one for the words, the marker order and the table. Page height with details closed: 6,350 px at 1440 and 9,330 px at 375; no horizontal overflow.
