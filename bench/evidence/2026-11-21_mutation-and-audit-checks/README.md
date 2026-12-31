# M5: audit chain verification, head export, group E (2026-11-21)

Default seed (224 audit events).

- `make_verify.txt`: `make verify`, exit 0. Policies proven, mutation table (also `2026-11-21_mutations.md` and `.json`, written by `python -m adce.verifier.mutate --report`), then `python -m adce.audit.chain verify`: 224 entries checked, valid.
- `live_audit_panel.txt`: `python demo/panels/live_audit.py`, the demo's audit panel. Valid with 224 entries. Editing event 113 (entry 113 of 224) inside a rolled-back owner transaction: verification fails at event 113 after 112 good entries. Editing it and recomputing its own hash: fails at event 114, the next entry, after 113. After both rollbacks: valid, 224.

Tests: `tests/adversarial/test_group_e_audit.py` (E1 twice, E2, E3 twice, E4, a broken link, and the seeded chain verifying) and `tests/integration/test_audit_endpoints.py` (both routes in-process; the head the walk computes equals the trigger's recorded head; verify writes nothing). E5, concurrent inserts, is `tests/integration/test_audit_chain.py`.

What the chain cannot detect, by test: E3 (the chain recomputed from an edit onward) and E4 (the last entries deleted) both pass verification. An anchored head exposes both; anchoring it outside the database is left to a deployment. Not built: the MongoDB `audit_archive`.

FIXES.md items 7 and 8: item 7 (the trigger) was built in Phase 3. Item 8 is the compile queue, which concerns policy compilation, not the audit chain, and stays unbuilt as recorded in OVERVIEW.md section 13. The specification followed here is DATA_MODEL.md section 8 (the serialisation), API.md (the two routes) and TESTING.md group E.
