# Policy compiler and verifier

This is the project's main contribution. Generating policies is engineering. Proving that a generated policy faithfully represents its artefact is the part that is not in the prior work.

## 1. What faithfulness means

**Status, 2026-11-20: built (M6).** `src/adce/verifier/` proves every installed policy on every governed table, and `make migrate` installs nothing that does not prove FAITHFUL. Evidence: `bench/evidence/2026-11-20_policy-verification/`.

**What P and A are** (gate decision G2, 2026-11-20, recorded in DECISIONS.md). P is the policy **as PostgreSQL stores it**: read back from `pg_policy` with `pg_get_expr`, parsed (`verifier/sqlexpr.py`) and given its SQL meaning in SMT (`verifier/encode.py`), including three-valued logic for the purpose setting, which can be NULL. A is the specification of section 2, written directly in SMT in `verifier/spec.py`, which deliberately does not import `semantics.py`: the policies are rendered from that module, and a proof comparing the module with itself would be circular. Because P comes from the stored text, the round trip of section 8 step 4 is part of the proof rather than a separate check, and a mutation anywhere in the rendering path, `CONJUNCTS` included, changes P and not A.

The comparison is on the **effective** predicate per role, command and clause: PostgreSQL admits a row when any permissive policy that applies to the role and command admits it and every restrictive one does, so an extra policy, or one granted to `PUBLIC`, is part of what is proven.

Faithfulness is two properties, checked separately, because reading a row and creating one are authorised by different predicates (section 2):

- **Read.** Let `A_read` be the set of rows an artefact authorises a session to see, update or delete, given the session's declared purpose and the current time, and `P_read` the set admitted by the installed `SELECT` policy and the `USING` and `WITH CHECK` clauses of `UPDATE` and `DELETE`. Faithful when `P_read = A_read`.
- **Create.** Let `A_create` be the set of new rows an artefact authorises a session to insert, and `P_create` the set admitted by the `INSERT` policy's `WITH CHECK`. Faithful when `P_create = A_create`.

A policy set is faithful when both hold. Proving both is a stronger claim than proving the read path alone: an enforcement system whose proof covers only what it shows says nothing about what it lets an application write and later attribute to an artefact.

Two distinct failures, which must never be reported as one number:

| Failure | Meaning | Severity |
|---|---|---|
| `OVER_PERMISSIVE` | A row exists in `P` but not in `A` | Security failure. The policy leaks |
| `UNDER_PERMISSIVE` | A row exists in `A` but not in `P` | Correctness failure. Legitimate access is blocked |

## 2. Artefact semantics, stated precisely

A row `r` of a governed table is authorised under artefact `a` and declared purpose `p` at time `t` when all of the following hold:

1. `r.lineage_id = a.lineage_id` (DECISIONS.md D4; the row's lineage, not its evidence artefact)
2. `a.status = ACTIVE`
3. `a.consent_start <= t < a.consent_expiry`
4. `p` is in the purpose set of `a`
5. `r.collected_at + a.data_life_days > t`
6. the category of `r`'s table is in the category set of `a`

Condition 6 is half static. The table's category is static: it comes from `consent.table_category` (DECISIONS.md D2) and is written into the policy as a literal when the policy is compiled. The artefact's category set is not static, so the conjunct is a runtime `EXISTS` over `consent.artefact_category` for that literal, served by its primary key. The installer refuses to install anything if a governed table has no `table_category` row (FIXES.md item 5); invariant check 8 catches such a table before anyone runs the installer. *(Corrected 2026-11-01: this said condition 6 was resolved entirely at compile time.)*

A new row `r` may be **created** under `a`, `p` and `t` when conditions 1 to 6 hold and also:

7. `r.artefact_id = a.artefact_id` (DECISIONS.md D1, amended 2026-11-01)

With conditions 1 and 2, `a` is the lineage's single ACTIVE artefact, so condition 7 says a new row's evidence tag names the artefact that authorises collecting it. Condition 7 applies to `INSERT` only. Rows collected before a supersession legitimately name the artefact that has since been superseded, and applying condition 7 to `UPDATE` would block maintenance of every such row (mutation M17).

In `semantics.py` these are two named predicates, `authorises_read` (conditions 1 to 6) and `authorises_create` (1 to 7), not one predicate with a flag. `artefact_id`, `lineage_id` and `collected_at` are not updatable by `adce_app` at all (column privileges, invariant check 12), so an `UPDATE` cannot change the row's inputs to the read predicate. Nor can `adce_app` supply `collected_at` on `INSERT` (migration 018): the default always applies.

Since at most one artefact per lineage is ACTIVE, condition 2 makes the existential over `a` a lookup of that lineage's single ACTIVE artefact. Superseding an artefact therefore changes which purposes cover a lineage's rows without re-tagging any row.

This list is the specification. Both the compiler and the verifier are written against it, so write it down once, in `src/adce/compiler/semantics.py`, and derive both from that module. If they are written independently there is a real risk they share a misunderstanding and the proof becomes circular. Guard against that with the mutation tests in section 7, which inject faults into the compiler only.

## 3. The intermediate representation

*(Rewritten 2026-11-20 against `src/adce/compiler/semantics.py`. The earlier text keyed the row on `artefact_id` and had no category condition; both changed with DECISIONS.md D4 and D2.)*

The compiler does not emit SQL directly. It holds the predicate as a small IR, renders it to SQL for installation, and encodes it to SMT for the proof. One source, two targets, so the thing proven is the thing installed.

**What exists today.** `semantics.py` already holds the IR's content, though not yet as a separate tree object:

- `Condition`, an enum of the seven conditions of section 2.
- `CONJUNCTS`, the ordered list of `Conjunct(condition, commands)`. Each conjunct names the policy commands it applies to; all four (`SELECT`, `INSERT`, `UPDATE`, `DELETE`) by default, `INSERT` only for condition 7.
- `conditions_for(command)` selects the conjuncts for one command: `READ_CONDITIONS` (1 to 6) for `SELECT`, `UPDATE` and `DELETE`, `CREATE_CONDITIONS` (1 to 7) for `INSERT`, and `ERASE_CONDITIONS` (`READ_CONDITIONS` without condition 4) for the lifecycle role.
- `conjunct_sql(condition, row, category)` renders one condition; `authorised_sql` wraps the selected conditions in one `EXISTS` over `consent.consent_artefact a`, joined to `consent.artefact_purpose ap` only when condition 4 is present. `erasable_sql` is `NOT` of that `EXISTS` over `ERASE_CONDITIONS`.

So each installed policy is determined by three things: the governed table (which names the row, `app.<table>`), its data category from `consent.table_category` (a compile-time literal in condition 6), and the policy's command. Written as IR:

```json
{
  "table": "app.txn",
  "category": "BANK_TRANSACTIONS",
  "command": "INSERT",
  "quantifier": "EXISTS",
  "conditions": ["LINEAGE", "STATUS_ACTIVE", "WITHIN_WINDOW", "PURPOSE_IN_SET",
                 "WITHIN_DATA_LIFE", "CATEGORY_COVERED", "EVIDENCE_IS_ACTIVE"]
}
```

For the lifecycle role's two policies the quantifier is `NOT EXISTS` and the conditions are `ERASE_CONDITIONS`.

**What M6 built (2026-11-20).** The tree with two renderers is the policy expression itself: `semantics.py` renders it to SQL (`conjunct_sql`, `authorised_sql`), PostgreSQL stores it, `verifier/sqlexpr.py` parses the stored text back into a tree, and `verifier/encode.py` renders that tree to SMT. So the SMT side is rendered from what the database holds, not from the module's own objects. An entry in `semantics.ASSUMPTIONS` without an SMT encoder is a build failure (`test_an_assumption_without_an_encoder_fails_the_build`).

## 4. Generic policy versus per-artefact specialisation

**Default: one generic policy per governed table**, parameterised by artefact state read at query time. Reasons:

- PostgreSQL evaluates every policy on a table for every query, so one policy per artefact would mean thousands of predicates per query.
- Artefact state changes often, policies change rarely. A generic policy means withdrawal is a row update, not a DDL change.
- DDL takes locks. Issuing `CREATE POLICY` on every artefact arrival would serialise ingestion against queries.

**Per-artefact specialisation is generated and verified but not installed**, except in the specialisation experiment described in `docs/evaluation/EVALUATION.md`. The verifier proves the generic policy correct for all artefacts by universally quantifying over artefact fields, which is a stronger result than proving it for one artefact at a time.

So the practical claim is: the installed generic policy is faithful for every artefact satisfying the artefact schema invariants.

## 5. SMT encoding

*(Rewritten 2026-11-20 against `semantics.py`, and built the same day in `src/adce/verifier/`: `encode.py` for P, `spec.py` for A, `assumptions.py` for the table below.)*

**Sorts and variables.** Times are integers (epoch seconds), so every time is finite by construction. Identifiers and codes are uninterpreted values compared only for equality.

| Symbol | Sort | Meaning |
|---|---|---|
| `t` | Int | the evaluation instant, `clock_timestamp()` (D7); universally quantified |
| `p` | Code, or absent | the declared purpose, `current_setting('app.purpose', true)`; absent models both NULL and the empty string, and equals no code |
| `r.lineage`, `r.artefact` | Id | the row's enforcement tag and evidence tag |
| `r.collected` | Int | `collected_at` |
| `cat` | Code | the table's category, a literal fixed per policy |
| `A` | uninterpreted sort | artefacts |
| `id(a)`, `lineage(a)` | A to Id | `artefact_id`, `lineage_id` |
| `status(a)` | A to Status | enum: ACTIVE, WITHDRAWN, EXPIRED, SUPERSEDED |
| `start(a)`, `expiry(a)` | A to Int | `consent_start`, `consent_expiry` |
| `life(a)` | A to Int | `data_life_days` |
| `covers_purpose(a, c)` | A, Code to Bool | `c` is in the artefact's `artefact_purpose` set |
| `covers_cat(a, c)` | A, Code to Bool | `c` is in the artefact's `artefact_category` set |

**The predicates.** With `day = 86400`:

```
read(r, p, t)   = EXISTS a: lineage(a) = r.lineage
                         AND status(a) = ACTIVE
                         AND start(a) <= t AND t < expiry(a)
                         AND p is present AND covers_purpose(a, p)
                         AND r.collected + life(a) * day > t
                         AND covers_cat(a, cat)
create(r, p, t) = EXISTS a: (the read conjuncts) AND id(a) = r.artefact
erasable(r, t)  = NOT EXISTS a: (the read conjuncts without the purpose conjunct)
```

**Assumptions.** Every entry in `semantics.ASSUMPTIONS` is a property the database guarantees through a named constraint or index, and a test (`test_every_proof_assumption_is_enforced_by_the_schema`) checks that each named object exists. The encoder adds each one to the solver:

| `ASSUMPTIONS` entry | Enforced by | SMT form |
|---|---|---|
| expiry after start | `consent_artefact_check` | `expiry(a) > start(a)` for all `a` |
| data life positive | `consent_artefact_data_life_days_check` | `life(a) > 0` |
| data life at most 36500 | `consent_artefact_data_life_days_max` | `life(a) <= 36500` |
| window finite | `consent_artefact_window_finite` | integers are finite; bounds as below |
| `collected_at` finite, before 10000-01-01 | `<table>_collected_at_range` | `r.collected < 253402300800` |
| at most 32 purposes, 16 categories | `artefact_purpose_at_most_32`, `artefact_category_at_most_16` | finite-set bound on `covers_purpose`, `covers_cat` |
| codes match `[A-Z_]{1,64}` | `purpose_code_format`, `data_category_code_format` | codes drawn from a finite alphabet; absent `p` matches no code |
| at most one ACTIVE artefact per lineage | `consent_artefact_one_active_per_lineage` | `status(a1) = status(a2) = ACTIVE AND lineage(a1) = lineage(a2)` implies `a1 = a2` |

Without the last assumption the solver can build two ACTIVE artefacts in one lineage and report a spurious `OVER_PERMISSIVE` counterexample the database cannot contain.

From M6, an entry in `semantics.ASSUMPTIONS` with no SMT encoder is a build failure, by the same rule as a condition with only one renderer (section 3). String-length caps on handles, purpose text and signatures are deliberately not assumptions; the reason is recorded beside `ASSUMPTIONS` in `semantics.py`.

**Two queries per property, read and create.**

```
# over-permissive check
assert policy_formula AND NOT authoritative_formula
# unsat means the policy never admits a row the semantics forbid

# under-permissive check
assert authoritative_formula AND NOT policy_formula
# unsat means the policy never blocks a row the semantics permit
```

Both `unsat` gives `FAITHFUL`. Either `sat` yields a model, which is decoded into a readable counterexample and stored in `consent.verification_result.counterexample`.

Set a solver timeout (default 30 seconds, configurable). Timeout gives `UNKNOWN`, which is **not** treated as success. An `UNKNOWN` policy is not installed.

## 6. Counterexample format

```json
{
  "outcome": "OVER_PERMISSIVE",
  "witness": {
    "artefactStatus": "WITHDRAWN",
    "now": "2026-10-05T12:00:00Z",
    "consentWindow": ["2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z"],
    "declaredPurpose": "LOAN_ASSESSMENT",
    "purposeCovered": true,
    "collectedAt": "2026-02-01T00:00:00Z",
    "dataLifeDays": 365
  },
  "explanation": "policy admits the row although artefact status is WITHDRAWN",
  "reproSql": "-- minimal script that reproduces the leak"
}
```

`reproSql` matters: a counterexample a human can run is worth far more than a model dump, and it is what you show in a demo.

## 7. Mutation testing, which is how you prove the verifier works

**Result, 2026-11-20, updated 2026-11-21.** 17 compiler mutations plus 6 artefact mutations, of which 20 are implemented (M1 to M10, M11 with F1, M15 with F5, M16, M17 and A1 to A6) and 3 deferred to Tier 3 (M12 to M14, which need feature F4). All 20 implemented mutations are detected with the expected verdict. The table, with each counterexample, is `bench/evidence/2026-11-20_policy-verification/2026-11-20_mutations.md`, produced by `python -m adce.verifier.mutate --report`; the same mutations run as tests in `tests/integration/test_verifier.py`. Running the harness found one gap in the verifier itself: PostgreSQL prints a top-level column unqualified (`amount > 0`), which the first parser refused, so M6 came back `UNKNOWN` instead of `UNDER_PERMISSIVE`. The parser now resolves an unqualified column to the one table in scope that has it and refuses an ambiguous one.

A verifier that always answers `FAITHFUL` would pass every test on correct input. So the verifier is validated by deliberately breaking things and confirming it objects.

**Compiler mutations** (inject into the compiler, run verification, expect a specific outcome):

| # | Mutation | Expected |
|---|---|---|
| M1 | Drop the `status_active` conjunct | `OVER_PERMISSIVE` |
| M2 | Drop the `purpose_in_set` conjunct | `OVER_PERMISSIVE` |
| M3 | Drop `within_data_life` | `OVER_PERMISSIVE` |
| M4 | Use `<=` instead of `<` on `consent_expiry` | `OVER_PERMISSIVE`, boundary only |
| M5 | Compare against the wrong artefact column | `OVER_PERMISSIVE` |
| M6 | Add a spurious extra conjunct, for example `amount > 0` | `UNDER_PERMISSIVE` |
| M7 | Treat NULL purpose as matching everything | `OVER_PERMISSIVE` |
| M8 | Use `OR` where `AND` is required between conjuncts | `OVER_PERMISSIVE` |
| M9 | Use artefact start without expiry | `OVER_PERMISSIVE` |
| M10 | Compute data life in hours rather than days | both, depending on direction; assert the specific one |
| M16 | Drop the evidence conjunct (condition 7) from `authorises_create` | `OVER_PERMISSIVE` on the **create** property. **Not** over-permissive on the read property, since it admits no extra reads: this is the mutation that shows the two properties are checked separately |
| M17 | Apply the evidence conjunct to `UPDATE` as well | `UNDER_PERMISSIVE` on the read property: legitimate maintenance of rows whose evidence artefact has been superseded is blocked |

**Artefact mutations** (valid compiler, corrupted artefact):

| # | Mutation | Expected |
|---|---|---|
| A1 | Add a purpose never granted | Signature verification rejects it before compilation |
| A2 | Extend expiry past the signed value | Signature rejects |
| A3 | Artefact whose purpose set is empty | Compiles to a predicate admitting nothing; verification `FAITHFUL` |
| A4 | Artefact with `consent_expiry <= consent_start` | Rejected by schema CHECK at ingestion |

Report the result as a table: mutation, expected outcome, detected, solver time. Any mutation the verifier misses is a finding you must report rather than quietly fix and forget.

## 8. From verified IR to installed policy

*(As built, 2026-11-20. `src/adce/compiler/install.py`, run by `make migrate`.)*

1. Render every policy of every governed table from `semantics.py`.
2. In one transaction, drop the existing policies on schema `app` and create the rendered ones.
3. **Read every policy back from `pg_policy` and prove it** against the specification, in the same transaction (section 1). This is the re-parse step: what is proven is the text the database stores, not the text that was sent.
4. If every clause is `FAITHFUL`, mark earlier `consent.policy_version` rows not installed, write one `policy_version` row per policy (the stored text, its parsed tree, a hash, the solver version and each clause's verdict) and one `verification_result` row, and commit.
5. Otherwise roll back, so the policies already in force stay, and record the refused attempt (`installed = false`, with the outcome and counterexample) in a separate transaction.

`/v1/health` counts a policy as verified only while the text PostgreSQL enforces equals the text that was proven, so a policy edited after installation drops back to unverified (`tests/integration/test_verifier.py`).

Not built: the `COMPILED` and `VERIFIED` audit events, which arrive with the audit chain (M5, Tier 2).

## 9. Known limits, state them in the report

Modelling choices of the verifier, each a limit of what the proof says:

- Times are integer seconds. Every `clock_timestamp()` call in one evaluation is the same instant `t`, although PostgreSQL's calls differ by microseconds. `now()` and `transaction_timestamp()` are a separate instant no later than `t`, so a policy reading them is not the specified policy (`test_now_is_not_the_evaluation_instant`).
- The encoder covers the SQL a policy needs: comparisons, `AND`, `OR`, `NOT`, `IS [NOT] NULL`, arithmetic, `EXISTS` over the three consent tables with joins, `clock_timestamp`, `current_setting(..., true)`, `make_interval` and casts. Anything else is reported as `UNKNOWN` and refused, never guessed.
- The proof covers each role's effective predicate per command and clause. It does not model PostgreSQL's rule that `UPDATE` and `DELETE` also apply `SELECT` policies when they read a column; the `SELECT` policy is proven separately, so the combination is covered by its parts, but the combination itself is not encoded.
- The caps on purposes (32) and categories (16) per artefact are declared assumptions whose encoder adds no formula: the predicates only ask whether a set contains one code, so the proof holds for sets of any size, which is the stronger result. `verifier/assumptions.py` states this beside each such encoder.

- The proof covers the policy predicate, not PostgreSQL's implementation of row-level security. A bug in the engine is outside the model.
- The proof assumes the session purpose is set truthfully by the session. The threat model is forgetful or buggy applications, not an application deliberately declaring a false purpose. Say this explicitly.
- A role can preset a purpose for its own future sessions with `ALTER ROLE <itself> SET app.purpose = ...`; PostgreSQL lets an ordinary role change its own defaults. It is not a toggle within a statement and not a leak: the preset is one purpose for a whole session, and the session helper's `SET LOCAL` overrides it. It does mean a session that never declares a purpose can still have one, so "no purpose declared" and "no purpose in force" are not the same thing for a role that has done this. Recorded so it is not discovered as a surprise.
- The reference artefact format requires second-precision timestamps, and the official Consent Manager format, which commonly carries milliseconds, cannot be translated into it: rewriting a timestamp after signing changes the signed bytes. Supporting it means an adapter with that format's own canonicalisation rule, verifying over its own bytes (SIGNING.md section 6a item 6).
- The predicate reads `clock_timestamp()`, so an artefact that expires during a long transaction stops authorising reads in that transaction (DECISIONS.md D7, test D3). This does not fix D2, which is MVCC snapshot isolation rather than clock choice: a REPEATABLE READ transaction whose snapshot predates a withdrawal keeps seeing the artefact as ACTIVE, whatever clock the predicate reads. Feature F1 is what addresses D2.
- Reference data has to be provisioned before artefacts arrive. An artefact naming a purpose or category this fiduciary has not registered is refused at step 8b (SIGNING.md section 6a item 11), so a Consent Manager naming a purpose the fiduciary does not implement gets its artefact refused. That is a deployment requirement, not a bug: a fiduciary cannot honour consent to something it does not do.
- Side channels are mostly out of scope: timing and error messages can reveal the existence of hidden rows, which is a known research area, not something this project solves. The constraint-violation channel is the exception, for this schema: F2 (2026-11-21) closes the channels the analyser found and states the one bit it leaves (docs/DECISIONS.md D10). The proof does not cover any of it.
- `UNKNOWN` outcomes grow with predicate complexity. Report how many occurred rather than hiding them.
