# Audit anchors, evidence

Commit `4e53310` (the commit that adds the anchors; evidence files added after it), 2026-11-21T11:09Z. One machine, PostgreSQL 17.11, MongoDB 7.0.14 (evidence store and the separate anchor store).

What was built: `src/adce/audit/anchor.py`, a second MongoDB (`mongo-anchor`, authentication on) with an insert-only `anchor_writer` and a find-only `anchor_reader`, ES256-signed (position, head hash) anchors written after a withdrawal commits (before the response) and by `make anchor-watch` when the head has moved, verification against every anchor (`POST /v1/audit/verify` gains an `anchors` member), the seed's reset of the store when it restarts the chain, and the demo panel.

## The group E anchor tests, `pytest -v` output

```
tests/adversarial/test_group_e_anchor.py::test_e6_the_writer_can_insert_and_do_nothing_else PASSED
tests/adversarial/test_group_e_anchor.py::test_e6_the_reader_can_read_and_cannot_write PASSED
tests/adversarial/test_group_e_anchor.py::test_a_fresh_anchor_verifies PASSED
tests/adversarial/test_group_e_anchor.py::test_e7_a_cut_tail_up_to_the_last_anchor_is_detected PASSED
tests/adversarial/test_group_e_anchor.py::test_e8_a_chain_rewritten_with_hashes_recomputed_is_broken_against_an_anchor PASSED
tests/adversarial/test_group_e_anchor.py::test_e8_an_older_anchor_covers_an_edit_made_before_it PASSED
tests/adversarial/test_group_e_anchor.py::test_e9_an_edit_after_the_last_anchor_is_not_detected PASSED
tests/adversarial/test_group_e_anchor.py::test_e9_a_cut_after_the_last_anchor_is_not_detected PASSED
tests/adversarial/test_group_e_anchor.py::test_e10_an_anchor_signed_with_another_key_is_rejected_and_hides_nothing PASSED
tests/adversarial/test_group_e_anchor.py::test_e10_forged_anchors_alone_do_not_count_as_protection PASSED
tests/adversarial/test_group_e_anchor.py::test_e10_an_anchor_edited_in_the_store_fails_its_signature PASSED
tests/adversarial/test_group_e_anchor.py::test_e10_two_signed_anchors_for_one_position_with_different_hashes_are_broken PASSED
tests/adversarial/test_group_e_anchor.py::test_a_chain_that_does_not_verify_is_not_anchored PASSED
tests/adversarial/test_group_e_anchor.py::test_an_unreachable_store_is_reported_not_raised PASSED
tests/adversarial/test_group_e_anchor.py::test_a_missing_signing_key_is_reported_not_raised PASSED
tests/adversarial/test_group_e_anchor.py::test_the_timer_anchors_only_when_the_head_moved PASSED
tests/adversarial/test_group_e_anchor.py::test_the_signature_names_the_key_and_covers_the_payload PASSED
tests/adversarial/test_group_e_audit.py::test_seeded_chain_verifies PASSED
tests/adversarial/test_group_e_audit.py::test_e1_edited_entry_is_found_exactly PASSED
tests/adversarial/test_group_e_audit.py::test_e1_edited_event_type_is_found_exactly PASSED
tests/adversarial/test_group_e_audit.py::test_e2_edit_with_its_hash_recomputed_fails_at_the_next_entry PASSED
tests/adversarial/test_group_e_audit.py::test_e3_whole_chain_recomputed_after_an_edit_passes PASSED
tests/adversarial/test_group_e_audit.py::test_e3_but_the_exported_head_changes PASSED
tests/adversarial/test_group_e_audit.py::test_e4_truncated_tail_passes PASSED
tests/adversarial/test_group_e_audit.py::test_unreached_entry_reported_when_a_link_is_broken PASSED
tests/integration/test_seed_anchor_reset.py::test_reloading_the_seed_empties_the_anchor_store PASSED
tests/integration/test_seed_anchor_reset.py::test_an_unreachable_store_does_not_stop_the_seed_but_says_so PASSED
tests/integration/test_audit_endpoints.py::test_verify_endpoint_reports_a_valid_chain PASSED
tests/integration/test_audit_endpoints.py::test_head_endpoint_matches_the_chain_and_the_trigger_head PASSED
tests/integration/test_audit_endpoints.py::test_verify_never_writes PASSED
tests/integration/test_audit_endpoints.py::test_verify_endpoint_has_no_anchors_member_unless_verification_is_configured PASSED
tests/integration/test_audit_endpoints.py::test_verify_endpoint_reports_the_anchors_when_configured PASSED
tests/integration/test_audit_endpoints.py::test_verify_endpoint_says_so_when_the_anchor_store_cannot_be_read PASSED
======================== 33 passed, 1 warning in 5.30s ========================
```

## The withdrawal path, `pytest -v`

```
tests/integration/test_ingestion.py::test_a_withdrawal_anchors_the_chain_head_before_it_responds PASSED
tests/integration/test_ingestion.py::test_a_withdrawal_stands_when_the_anchor_store_is_unreachable PASSED
tests/integration/test_ingestion.py::test_without_anchoring_the_response_has_no_anchor_member PASSED
================= 3 passed, 30 deselected, 1 warning in 1.28s =================
```

## Negative controls: the tests fail when the detection is removed

Run on 2026-11-21 against this commit's `anchor.py`, each by editing one line and restoring it:

- the hash comparison at an anchored position replaced by `if False`: 3 failed (E8 both, and the forged-anchor test E10), 14 passed;
- the cut-tail comparison (`position > len(chain)`) replaced by `if False`: 1 failed (E7), 16 passed (the unguarded index raised IndexError).

Restored afterwards; 17 passed.

## `make smoke-http` against the container built from this commit (offline build)

```
PASS  GET /v1/health is 200 with every policy verified  (200 {'status': 'ok', 'postgres': 'up', 'mongo': 'up', 'pendingErasureTasks': 17, 'verifiedPol
PASS  POST /v1/artefacts, signed: 201  (201 {'artefactId': 'c276ad9f-78e2-405e-84f3-e01399bd48f4', 'status': 'ACTIVE', 'sourceDocId': 'c276ad9f-78e2-4
PASS  GET /v1/artefacts/{id}/raw returns the exact bytes sent, byte for byte  (200, 965 bytes back, 965 sent)
PASS  POST the same bytes again: 200 duplicate  (200 {'artefactId': 'c276ad9f-78e2-405e-84f3-e01399bd48f4', 'status': 'ACTIVE', 'duplicate': True, 'co
PASS  POST a tampered copy: 422 SIGNATURE_INVALID, not stored  (422 {'error': 'SIGNATURE_INVALID', 'detail': 'signature does not verify', 'step': 6, '
PASS  POST /v1/artefacts/{id}/withdraw: 202  (202 {'artefactId': 'c276ad9f-78e2-405e-84f3-e01399bd48f4', 'status': 'WITHDRAWN', 'withdrawalId': 'd1eb3
PASS  the withdrawal's response carries an anchor written before it responded  ({'status': 'anchored', 'chainPosition': 228, 'headHash': '281c3d474bd7
PASS  after the withdrawal the lineage has no ACTIVE artefact  (0 active)
PASS  POST /v1/audit/verify: 200, valid, every event checked  (200 {'entriesChecked': 228, 'valid': True, 'latestEventId': 411, 'latestHash': '281c3d4
PASS  POST /v1/audit/verify: the anchors are valid and the withdrawal's anchor is the last  ({'valid': True, 'anchored': True, 'anchorsChecked': 2, 'r
PASS  GET /v1/audit/head: 200, equal to the head the trigger recorded  (200 {'latestEventId': 411, 'latestHash': '281c3d474bd79917df4156a917c448c53ee6
11 of 11 checks passed against http://127.0.0.1:8000
```

## The anchored verifier on the live chain

```
{
  "valid": true,
  "anchored": true,
  "anchorsChecked": 2,
  "rejectedAnchors": 0,
  "chain": {
    "entriesChecked": 228,
    "valid": true,
    "latestEventId": 411,
    "latestHash": "281c3d474bd79917df4156a917c448c53ee6070682239fd0881647a29770b85f"
  },
  "entriesInChain": 228,
  "lastAnchor": {
    "chainPosition": 228,
    "headHash": "281c3d474bd79917df4156a917c448c53ee6070682239fd0881647a29770b85f",
    "anchoredAt": "2026-11-21T11:10:08.528595Z",
    "reason": "withdrawal"
  },
  "entriesAfterLastAnchor": 0
}
```

## The demo panel's script (`python demo/panels/live_audit.py`), summarised

```
anchoring: {'available': True, 'outcome': {'status': 'already anchored'}, 'count': 2}
edit               chain alone valid=False  against anchors valid=False CHAIN_INVALID
edit_and_rehash    chain alone valid=False  against anchors valid=False CHAIN_INVALID
rewrite_from_edit  chain alone valid=True   against anchors valid=False ANCHOR_HASH_MISMATCH
cut_tail           chain alone valid=True   against anchors valid=False CHAIN_SHORTER_THAN_ANCHOR
after rollbacks: chain valid = True
```

## What this does and does not show

Detects, up to the last anchor (by test): a chain rewritten from an edit onward with every hash recomputed; a cut tail; an anchor signed by another key (rejected, counted, hides nothing); an anchor edited in the store (fails its signature); two signed anchors for one position with different hashes (BROKEN). The writer credential can only insert (E6).

Does not cover, by test (E9) or by design:

- entries added after the last anchor: an edit or a cut confined to them is not detected. The gap is whatever accrued since the last anchor, and is bounded by the timer interval only while the timer runs. `make anchor-watch` runs the timer (default 60 s, a chosen setting, not a measurement); nothing in the Compose stack starts it. Withdrawals are anchored before they respond, so the gap after a withdrawal is zero unless the store was unreachable (the response then says `unavailable`);
- an attacker who controls the database, the anchor store (its admin credential included; the seed uses it to reset the store) and the signing key can rewrite the chain and forge anchors. On this one-machine setup the database, the store and the key share a host;
- anchoring adds work before a withdrawal responds. That cost is not measured; the E2 runs were made without anchoring configured.
