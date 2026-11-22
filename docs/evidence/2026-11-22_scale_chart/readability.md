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
