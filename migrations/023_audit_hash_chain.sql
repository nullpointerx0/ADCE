-- The audit log is a hash chain from its first entry (FIXES.md item 7).
--
-- Phase 3 writes the first consent events (GRANTED, SUPERSEDED, WITHDRAWN,
-- ERASED), so the chain starts here rather than at M5: placeholder hashes
-- backfilled later would leave a period in the chain's own history when it
-- was not a chain. Verification (POST /v1/audit/verify), the head export and
-- the group E attacks stay with M5.
--
-- Canonical serialisation, fixed from here on (DATA_MODEL.md section 8):
--   prev_hash RS artefact_id RS event_type RS actor RS payload RS occurred_at
-- with RS = chr(30), payload as jsonb text (jsonb normalises key order), and
-- occurred_at in UTC as YYYY-MM-DD"T"HH24:MI:SS.US. The genesis entry chains
-- onto 64 zeros.
--
-- The chain's order is the order inserts take the lock, which is not always
-- event_id order: an identity value is assigned before a BEFORE trigger runs,
-- so two concurrent inserts can take ids in one order and the lock in the
-- other. The head therefore lives in a one-row table updated under the lock,
-- and UNIQUE (prev_hash) makes a fork impossible: no two entries can chain
-- onto the same predecessor. Verification follows the prev_hash links.
--
-- The trigger takes a transaction-scoped advisory lock, reads the head, sets
-- prev_hash and hash (overriding whatever the inserter supplied) and moves
-- the head. It is SECURITY DEFINER, owned by adce_owner, so that inserting
-- roles need INSERT on the log only; it touches consent_event's head and no
-- governed table (invariant check 5).

CREATE TABLE consent.audit_chain_head (
  singleton  boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  hash       char(64) NOT NULL,
  event_id   bigint
);
INSERT INTO consent.audit_chain_head (hash, event_id) VALUES (repeat('0', 64), NULL);
REVOKE ALL ON consent.audit_chain_head FROM PUBLIC;

ALTER TABLE consent.consent_event
  ADD CONSTRAINT consent_event_prev_hash_key UNIQUE (prev_hash);

CREATE FUNCTION consent.consent_event_chain() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  head char(64);
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('consent.consent_event chain'));
  SELECT h.hash INTO head FROM consent.audit_chain_head h FOR UPDATE;
  NEW.prev_hash := head;
  NEW.hash := encode(sha256(convert_to(
      NEW.prev_hash || chr(30) || NEW.artefact_id::text || chr(30) || NEW.event_type::text
      || chr(30) || NEW.actor || chr(30) || NEW.payload::text || chr(30)
      || to_char(NEW.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'),
      'UTF8')), 'hex');
  UPDATE consent.audit_chain_head SET hash = NEW.hash, event_id = NEW.event_id;
  RETURN NEW;
END
$$;

REVOKE ALL ON FUNCTION consent.consent_event_chain() FROM PUBLIC;

CREATE TRIGGER consent_event_chain
  BEFORE INSERT ON consent.consent_event
  FOR EACH ROW EXECUTE FUNCTION consent.consent_event_chain();
