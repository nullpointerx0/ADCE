-- F3 (FEATURES_V2.md): per-lineage crypto-shredding. Metadata only: the keys are NOT in PostgreSQL.
--
-- A designated column holds AES-GCM ciphertext under a per-lineage data key (DEK). The DEK, wrapped under a deployment
-- key (KEK) from the environment, lives in a key store outside PostgreSQL (a keys database on the second MongoDB), so a
-- PostgreSQL backup or WAL segment holds ciphertext and the rows below and nothing that decrypts (src/adce/crypto/shred.py,
-- docs/DECISIONS.md D12; gate G2, 2026-11-21: the specification kept the wrapped DEK in PostgreSQL, where a backup taken
-- before withdrawal would still contain it).
--
-- ``lineage_key`` says a key existed and when it was destroyed. A withdrawal marks it destroyed in the withdrawal's own
-- transaction (a trigger), so no read decrypts from the moment of commit; the key is then deleted from the store.
-- ``national_id_enc`` is added beside the existing columns rather than converting one of them from text to bytea: a
-- conversion would break every writer of customer rows, and the designation is explicit in ``encrypted_column``.
CREATE TABLE consent.lineage_key (
  lineage_id   uuid PRIMARY KEY,
  created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
  destroyed_at timestamptz
);
CREATE TABLE consent.encrypted_column (
  table_name  text NOT NULL,
  column_name text NOT NULL,
  reason      text NOT NULL,
  PRIMARY KEY (table_name, column_name)
);
INSERT INTO consent.encrypted_column VALUES
  ('customer', 'national_id_enc', 'a national identifier: genuinely sensitive, never filtered or indexed, so ciphertext costs nothing but the read');
REVOKE ALL ON consent.lineage_key, consent.encrypted_column FROM PUBLIC;
GRANT SELECT, INSERT (lineage_id) ON consent.lineage_key TO adce_app;
GRANT SELECT ON consent.encrypted_column TO adce_app;

ALTER TABLE app.customer ADD COLUMN national_id_enc bytea;
GRANT INSERT (national_id_enc), UPDATE (national_id_enc) ON app.customer TO adce_app;

CREATE FUNCTION consent.fn_lineage_key_destroy() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  UPDATE consent.lineage_key SET destroyed_at = clock_timestamp() WHERE lineage_id = NEW.lineage_id AND destroyed_at IS NULL;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION consent.fn_lineage_key_destroy() FROM PUBLIC;
CREATE TRIGGER consent_artefact_lineage_key_destroy AFTER UPDATE OF status ON consent.consent_artefact
  FOR EACH ROW WHEN (NEW.status = 'WITHDRAWN' AND OLD.status IS DISTINCT FROM 'WITHDRAWN')
  EXECUTE FUNCTION consent.fn_lineage_key_destroy();
