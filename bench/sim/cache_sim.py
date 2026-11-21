"""A SIMULATED caching enforcement arm (DECISIONS.md D6; EVALUATION.md E2 comparison arm).

Nothing here is a cache in the enforcement path: ADCE has none, and nothing
under ``src/adce`` imports this module (invariant check 11). It asks what a
policy cache with a time-to-live would have done to the reads E2 recorded.

Model, worst case for the cache: a decision refreshed just before a
withdrawal commits is reused for a whole TTL, so every read in the TTL after
the commit is stale. The stale window is therefore the TTL itself; the
number of stale reads is the read rate E2 measured (reads per second of the
poller, which issues a new transaction per read as fast as it can) times the
TTL. E2's poller stops a few reads after exclusion, so its trace is too
short to replay directly against long TTLs; the measured rate is what this
uses.

Every number this writes is SIMULATED and labelled so in the file name, the
column names and the summary.
"""

import csv
import statistics
from datetime import datetime


def _rate(r: dict) -> float | None:
    times = [datetime.fromisoformat(t) for t in r["poll_times"]]
    if len(times) < 2:
        return None
    span = (times[-1] - times[0]).total_seconds()
    return (len(times) - 1) / span if span > 0 else None


def run(runs: list[dict], ttls: list[float], out) -> list[dict]:
    rates = [x for x in (_rate(r) for r in runs) if x]
    rate = statistics.median(rates)
    rows = [{"ttl_s": ttl, "runs": len(runs), "measured_reads_per_s_median": round(rate, 1),
             "simulated_stale_window_s_worst": ttl,
             "simulated_stale_reads_worst": round(rate * ttl)} for ttl in ttls]
    raw = out / "raw"
    raw.mkdir(exist_ok=True)
    with open(raw / "SIMULATED_cache_arm.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows
