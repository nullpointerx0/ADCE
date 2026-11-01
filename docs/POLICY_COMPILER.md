# Policy compiler and verifier

This is the project's main contribution. Generating policies is engineering. Proving that a generated policy faithfully represents its artefact is the part that is not in the prior work.

## 1. What faithfulness means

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

The compiler does not emit SQL directly. It emits a small IR, which is then rendered to SQL and separately encoded to SMT. One source, two targets, so the thing proven is the thing installed.

```json
{
  "table": "app.txn",
  "lineage_ref": "app.txn.lineage_id",
  "collected_at_ref": "app.txn.collected_at",
  "conjuncts": [
    {"kind": "status_active"},
    {"kind": "within_window"},
    {"kind": "purpose_in_set", "source": "session"},
    {"kind": "within_data_life"},
    {"kind": "evidence_is_active", "commands": ["INSERT"]}
  ],
  "static_guard": {"category": "BANK_TRANSACTIONS"}
}
```

Each conjunct carries `commands`, the policy commands it applies to, defaulting to all four (`SELECT`, `INSERT`, `UPDATE`, `DELETE`). The predicate for a command is the conjunction of the conjuncts whose `commands` include it, so the read and create predicates are rendered from one list.

Each conjunct kind has exactly two renderers: `to_sql()` and `to_smt()`. Adding a conjunct kind without both is a build failure.

## 4. Generic policy versus per-artefact specialisation

**Default: one generic policy per governed table**, parameterised by artefact state read at query time. Reasons:

- PostgreSQL evaluates every policy on a table for every query, so one policy per artefact would mean thousands of predicates per query.
- Artefact state changes often, policies change rarely. A generic policy means withdrawal is a row update, not a DDL change.
- DDL takes locks. Issuing `CREATE POLICY` on every artefact arrival would serialise ingestion against queries.

**Per-artefact specialisation is generated and verified but not installed**, except in the specialisation experiment described in `docs/EVALUATION.md`. The verifier proves the generic policy correct for all artefacts by universally quantifying over artefact fields, which is a stronger result than proving it for one artefact at a time.

So the practical claim is: the installed generic policy is faithful for every artefact satisfying the artefact schema invariants.

## 5. SMT encoding

Variables, all uninterpreted except where noted:

| Variable | Sort | Meaning |
|---|---|---|
| `r_artefact`, `a_artefact` | Int (hashed id) | the row's artefact and the candidate artefact |
| `a_status` | Int enum | artefact status |
| `t`, `a_start`, `a_expiry`, `r_collected` | Int (epoch seconds) | times |
| `a_life_days` | Int, constrained positive | data life |
| `p_declared` | Int (hashed purpose code) | the session purpose |
| `covers(a, p)` | Bool function | purpose membership |

Artefact schema invariants added as assumptions, matching the CHECK constraints in the schema, because the proof only needs to hold for states the database can actually contain:

```
a_expiry > a_start
a_life_days > 0
a_life_days <= 36500
r_collected < 10000-01-01T00:00:00Z     (every time finite: integers are, by construction)
a_status in {ACTIVE, WITHDRAWN, EXPIRED, SUPERSEDED}
at most one ACTIVE artefact per lineage_id
at most 32 purposes and 16 categories per artefact   (migration 017)
purpose and category codes match [A-Z_]{1,64}        (migration 017)
```

The last assumption matches the partial unique index `consent_artefact_one_active_per_lineage`. Without it the solver can construct two ACTIVE artefacts in one lineage and report a spurious `OVER_PERMISSIVE` counterexample. `semantics.ASSUMPTIONS` lists each assumption with the schema object that enforces it, and a test checks that each object exists.

From M6, an entry in `semantics.ASSUMPTIONS` with no SMT encoder is a build failure, by the same rule as a conjunct kind with only one renderer (section 3). Until M6 there is no encoder, so the assumptions are declared and backed by the schema but not yet encoded.

Two queries per policy:

```
# over-permissive check
assert policy_formula AND NOT artefact_formula
# unsat means the policy never admits a row the artefact forbids

# under-permissive check
assert artefact_formula AND NOT policy_formula
# unsat means the policy never blocks a row the artefact permits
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

1. Compile artefact state into IR.
2. Verify the IR.
3. Render IR to SQL.
4. **Re-parse the rendered SQL and check it matches the IR** before installing. This closes the gap between the proven object and the installed object, and without it the proof is about the IR and not about what the database actually runs.
5. Install inside a transaction. Record the `policy_version` row with `installed = true`.
6. Write `COMPILED` and `VERIFIED` audit events.

Step 4 is the one most likely to be skipped under time pressure. Do not skip it; it is the difference between a real verification result and a decorative one.

## 9. Known limits, state them in the report

- The proof covers the policy predicate, not PostgreSQL's implementation of row-level security. A bug in the engine is outside the model.
- The proof assumes the session purpose is set truthfully by the session. The threat model is forgetful or buggy applications, not an application deliberately declaring a false purpose. Say this explicitly.
- A role can preset a purpose for its own future sessions with `ALTER ROLE <itself> SET app.purpose = ...`; PostgreSQL lets an ordinary role change its own defaults. It is not a toggle within a statement and not a leak: the preset is one purpose for a whole session, and the session helper's `SET LOCAL` overrides it. It does mean a session that never declares a purpose can still have one, so "no purpose declared" and "no purpose in force" are not the same thing for a role that has done this. Recorded so it is not discovered as a surprise.
- The reference artefact format requires second-precision timestamps, and the official Consent Manager format, which commonly carries milliseconds, cannot be translated into it: rewriting a timestamp after signing changes the signed bytes. Supporting it means an adapter with that format's own canonicalisation rule, verifying over its own bytes (SIGNING.md section 6a item 6).
- The predicate reads `clock_timestamp()`, so an artefact that expires during a long transaction stops authorising reads in that transaction (DECISIONS.md D7, test D3). This does not fix D2, which is MVCC snapshot isolation rather than clock choice: a REPEATABLE READ transaction whose snapshot predates a withdrawal keeps seeing the artefact as ACTIVE, whatever clock the predicate reads. Feature F1 is what addresses D2.
- Reference data has to be provisioned before artefacts arrive. An artefact naming a purpose or category this fiduciary has not registered is refused at step 8b (SIGNING.md section 6a item 11), so a Consent Manager naming a purpose the fiduciary does not implement gets its artefact refused. That is a deployment requirement, not a bug: a fiduciary cannot honour consent to something it does not do.
- Side channels are out of scope: timing, error messages, and constraint violations can reveal the existence of hidden rows, which is a known research area, not something this project solves.
- `UNKNOWN` outcomes grow with predicate complexity. Report how many occurred rather than hiding them.
