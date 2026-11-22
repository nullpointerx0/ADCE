# Responsive chart check on main, 2026-11-22

Run on `main` at `b7e4c1b` (CI green, run 44970335163) after `make demo-ui`, in headless Chrome over the DevTools protocol at a true viewport, because the
clean clone at 673eea3 predates the commit that made the chart responsive. Screenshots: `chart_main_1440.png`, `chart_main_375.png`.

| Check | 1440 px | 375 px |
|---|---|---|
| Page scrollWidth against clientWidth | 1440 against 1440 | 375 against 375 |
| Chart box scrolls sideways | no | no |
| SVG width, drawn at its display width | 820 px (viewBox 820) | 313 px (viewBox 313) |
| Scale of the drawing on screen | 1.00 | 1.00 |
| Smallest text on screen | 13 px | 13 px |
| Text outside the drawing (clipped) | none, 21 text items | none, 18 text items |
| Marks (6 values, 2 legend) | 10 | 10 |
| Value labels | 1.0x, 1.7x, 4.2x, 13.7x, 20.0x, 43.4x | the same |
| Recorded stamp | Recorded 2026-11-21, commit c3b6bb4 (default seed); 2026-11-21, commit 71cdc4f (large seed) | the same |
| Accessible name | title "Enforcement overhead against rows read", description lists every value | the same |
| Console errors, failed requests | none | none |
