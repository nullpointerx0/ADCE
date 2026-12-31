# M0 gap log

A skeleton for the author's own reading. Nothing below says what any paper contains: every entry is **unverified, to be read by the author**. No claim in this file, or anywhere in the repository, is stated as novel on the strength of this log until the author has read the sources and filled in the verdicts.

## Decision rule (DECISIONS.md D5, fixed in advance)

> Log location: `docs/history/M0_GAP_LOG.md`, one dated entry per paper or source, each ending in one sentence on what ADCE adds that the source does not. Decision rule, fixed in advance so the finding does not get argued with afterwards: an adverse finding on contribution 1 (policy generation with machine-checked faithfulness) rescopes contribution 1 to the verification half and promotes the withdrawal-path measurement to the headline. It does not pause the build, because contribution 2 and the whole v1-versus-v2 comparison survive intact. An adverse finding on contribution 2 does pause the build, because nothing else carries the project.

## How to fill an entry

- **Overlaps**: yes, no or partly, decided by the author after reading.
- **What I verified**: the section, theorem, figure or experiment read, with page numbers.
- **Verdict**: one sentence on what ADCE adds that the source does not, or "adverse" with the reason, then the date.
- The "Repository's description" column points at where the repository already describes the source. Those descriptions were written before M0 and are themselves unverified: check them against the paper, and correct the repository where they are wrong.

## Contribution 1: generated policies with machine-checked faithfulness

**Claim, exactly:** ADCE generates PostgreSQL row-level security policies from signed consent artefacts and proves, with an SMT solver, that each installed policy (its text read back from the database catalogue) admits exactly the rows the specification admits, for reading and for creating rows, before the installation commits.

| Paper | Repository's description (unverified) | Overlaps with this claim | What I verified | Verdict |
|---|---|---|---|---|
| Blockaid (OSDI 2022) | `docs/history/FEATURES_V2.md`, F5 prior-art paragraph | | | |
| Ote (OSDI 2026) | `docs/history/FEATURES_V2.md`, F5 prior-art paragraph | | | |
| Konstantinidis, Holt, Chapman, *Enabling Personal Consent in Databases*, PVLDB 15(2), 2021 | `docs/history/PRD.md` section 2; `docs/OVERVIEW.md` related-work table | | | |
| *Compliance in Databases: A Study of Structural Policies and Query Optimization*, arXiv 2604.15861, 2026 | `docs/history/PRD.md` section 2; `docs/OVERVIEW.md` related-work table | | | |
| Sieve, arXiv 2511.14629, 2025 | `docs/history/PRD.md` section 2; `docs/OVERVIEW.md` related-work table | | | |
| Scope et al., per-principal crypto-shredding, DEXA 2021 | `docs/history/FEATURES_V2.md`, F3 | | | |

Status of every row: **unverified, to be read by the author.**

## Contribution 2: measurement of the withdrawal path

**Claim, exactly:** ADCE measures the withdrawal path, not only the read path: the time from a withdrawal's commit to new queries no longer returning the rows (L1), to the rows being physically deleted (L3a), and whether a transaction opened before the withdrawal still reads them, inside a system whose enforcement holds no cache.

| Paper | Repository's description (unverified) | Overlaps with this claim | What I verified | Verdict |
|---|---|---|---|---|
| Blockaid (OSDI 2022) | `docs/history/FEATURES_V2.md`, F5 prior-art paragraph | | | |
| Ote (OSDI 2026) | `docs/history/FEATURES_V2.md`, F5 prior-art paragraph | | | |
| Konstantinidis, Holt, Chapman, *Enabling Personal Consent in Databases*, PVLDB 15(2), 2021 | `docs/history/PRD.md` section 2; `docs/history/FEATURES_V2.md`, F1 | | | |
| *Compliance in Databases: A Study of Structural Policies and Query Optimization*, arXiv 2604.15861, 2026 | `docs/history/PRD.md` section 2 | | | |
| Sieve, arXiv 2511.14629, 2025 | `docs/history/PRD.md` section 2; `docs/history/FEATURES_V2.md`, F1; `docs/evaluation/EVALUATION.md` comparison arm | | | |
| Scope et al., per-principal crypto-shredding, DEXA 2021 | `docs/history/FEATURES_V2.md`, F3 | | | |

Status of every row: **unverified, to be read by the author.**

## Dated entries

None yet. Add one per source as it is read: date, source, what was read, the sentence on what ADCE adds, and the verdict.
