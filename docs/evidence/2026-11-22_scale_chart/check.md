# Scale chart change, 2026-11-22

Branch `ui/scale-chart`, one file changed (`demo/ui/index.html`) plus its tests. Measured in headless Chrome over the DevTools protocol at a true 1440 px and 375 px viewport.

## What changed
1. The old lines, which ran through all four query types of one seed, are gone. A line now joins the same query on the two data sizes, so different queries are never
   joined. Two of the four queries (one row by key, one account's rows) read the same number of rows on both seeds, so they have no line, only two points.
2. Every point carries its ratio and the two medians it was computed from, in milliseconds, without and then with enforcement (for example 13.7x, 1.20 to 16.5 ms for the
   aggregate over every row on the default seed). The numbers come from `baseline_median_ms` and `adce_median_ms` in the recorded summary files; nothing is measured or
   filled in. A value the file lacks is shown as "times not recorded" on the chart, in the table, in the chart's text description, and as "not recorded" in the values table
   behind How it works. Checked by blanking one value and one other in the page: each case shows the notice and nothing is invented.
3. How it works has the two sentences: overhead is per row read because the policy runs once for every row, so analytic full scans are the worst case; a per-statement
   precomputed allowed-lineage set is future work, because any change to the policy's shape must be re-verified.

On a phone the chart labels would not fit, so each point there is a letter and its ratio (A one row by key, B one account's rows, C three tables joined, D every row, aggregated),
and the times are in a four-row table directly beneath. On a wide screen the times are on the chart.

## Checks
| Check | 1440 px | 375 px |
|---|---|---|
| Text outside the drawing | none | none |
| Overlapping text items | none | none |
| Smallest text on screen | 12 px | 13 px |
| Labels with times on the chart | 8 | 0 (table of 4 rows instead) |
| Page scrollWidth against clientWidth | 1440 against 1440 | 375 against 375 |
| Console errors, failed requests | none | none |
| Words before the first control, overhead demo | 24 (unchanged) | 24 |

`tests/unit/test_demo_page.py`: 238 passed, including a new test that the chart has no line through different queries, takes its times from the recorded fields, says when one is missing,
and carries the two sentences. Screenshots: `scale_chart_1440.png`, `scale_chart_375.png`.

## Known imperfection
Where a label cannot sit beside its point without touching a line or another label, a thin leader line joins them. On the wide chart the labels of the default-seed join and aggregate points
sit a little away from their points for that reason, with leader lines.
