# E3 on the large seed, 2026-11-21

An additional data size for E3 (read-path overhead), with the same harness, queries and repetitions as the default-seed run in `bench/evidence/2026-11-21_e2-e3-withdrawal-and-overhead/`.

```
make seed-large SCALE=demo
python -m bench.run --only e3 --dataset large      # E3 only; the data is not changed or reloaded
```

`meta.json` records commit `71cdc4f` with a clean working tree, PostgreSQL 17.11, and the dataset as read from the database: 5,208 principals (5,000 from large seed 20261122 on top of seed 20261005), 6,162 artefacts, 274,017 transactions. N = 50 per cell after 5 warm-up runs, `VACUUM ANALYZE` first. Preliminary: one machine, one client, idle load.

| Query | Default seed ratio (`2026-11-21_e2-e3-withdrawal-and-overhead`) | Large seed ratio | Consent lookups, large |
|---|---|---|---|
| point | 1.00x | 1.12x | 1 |
| range | 1.69x | 1.73x | 14 |
| three-table join | 4.22x | **20.03x** | 200,466 |
| full aggregate | 13.70x | **43.36x** | 274,017 |

Every ratio is from `summary.json` in each run's folder; the large run's medians are 576.1 ms enforced against 13.3 ms baseline for the full aggregate. The overhead of reads that touch many rows grows with the data, because the policy performs one index lookup per row read. This is reported as a limitation (README, OVERVIEW.md section 16 item 12).
