"""The measurement harness (docs/evaluation/EVALUATION.md; sprint step S4).

    python -m bench.run --config bench/config.json            E2, E3 and the cache simulation
    python -m bench.run --config bench/config.json --only e2   one experiment
    python -m bench.run --only e3 --dataset large               E3 on the loaded large seed

Every number it reports is written by this harness to
``bench/results/<UTC timestamp>/``, with ``meta.json`` recording the git
commit, the seed, the run counts and the software versions; ``summary.md``
is generated from the raw files, never typed (CLAUDE.md, NFR3).

The harness changes the database: E2 ingests and withdraws artefacts of its
own and erases them. It ends by reloading the seed, so the database is in
its seeded state afterwards. It stops before starting, and between runs, if
free disk space falls under ``min_free_disk_gb``.
"""

import argparse
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

from bench import e2, e3, meta, report
from bench.sim import cache_sim

ROOT = Path(__file__).resolve().parents[1]


class LowDisk(RuntimeError):
    pass


def disk_guard(min_free_gb: float):
    def check():
        free = shutil.disk_usage(ROOT.anchor).free / 1e9
        if free < min_free_gb:
            raise LowDisk(f"free disk {free:.1f} GB is under {min_free_gb} GB; stopping")
        return free
    return check


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the evaluation workloads.")
    parser.add_argument("--config", default="bench/config.json")
    parser.add_argument("--only", choices=["e2", "e3"], default=None)
    parser.add_argument("--dataset", choices=["default", "large"], default="default",
                        help="large: E3 only, on the seed make seed-large loaded; nothing is reloaded")
    args = parser.parse_args(argv)
    if args.dataset == "large" and args.only != "e3":
        print("bench: --dataset large runs E3 only (E2 changes the data); add --only e3", file=sys.stderr)
        return 2
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    check = disk_guard(config["min_free_disk_gb"])
    try:
        free = check()
    except LowDisk as exc:
        print(f"bench: {exc}", file=sys.stderr)
        return 2
    out = ROOT / "bench" / "results" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out.mkdir(parents=True)
    info = meta.collect(config, free)
    info["dataset"] = meta.dataset(args.dataset)
    if args.dataset == "large" and not info["dataset"]["large_principals"]:
        print("bench: --dataset large, but no large seed is loaded; run make seed-large", file=sys.stderr)
        return 2
    (out / "meta.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    try:
        if args.only in (None, "e2"):
            runs = e2.run(config, out, check)
            if args.only is None:
                cache_sim.run(runs, config["cache_sim"]["ttl_seconds"], out)
        if args.only in (None, "e3"):
            e3.run(config, out)
    except LowDisk as exc:
        print(f"bench: {exc}", file=sys.stderr)
        return 2
    finally:
        if args.dataset == "default":  # E3 on the large seed changes nothing
            e2.restore_seed(config)
    report.write(out)
    print(f"results written to {out.relative_to(ROOT)}")
    print((out / "summary.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
