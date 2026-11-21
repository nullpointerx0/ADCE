-- F5 (FEATURES_V2.md): the audit event written when a request for a past instant is made on behalf of a role that
-- may not ask (the replay endpoint, src/adce/api/replay.py). Its own migration: a new enum value cannot be used in the
-- transaction that adds it.
ALTER TYPE consent.event_type ADD VALUE IF NOT EXISTS 'AS_OF_DENIED';
