-- F1 (FEATURES_V2.md): the audit event the fence worker writes when it acts on a session.
--
-- Its own migration, because a new enum value cannot be used in the transaction that adds it.
ALTER TYPE consent.event_type ADD VALUE IF NOT EXISTS 'FENCED';
