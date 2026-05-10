-- Optional local Apple Mail metadata/body cache with FTS5 search.

CREATE TABLE IF NOT EXISTS apple_mail_cache (
    message_id TEXT PRIMARY KEY,
    stable_ref TEXT NOT NULL UNIQUE,
    account_name TEXT,
    mailbox TEXT,
    subject TEXT NOT NULL DEFAULT '',
    sender_name TEXT,
    sender_email TEXT,
    received_at TEXT,
    sent_at TEXT,
    unread INTEGER NOT NULL DEFAULT 0,
    flagged INTEGER NOT NULL DEFAULT 0,
    body_preview TEXT NOT NULL DEFAULT '',
    body_text TEXT,
    source_mode TEXT NOT NULL DEFAULT 'native',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    indexed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_apple_mail_cache_received_at ON apple_mail_cache(received_at DESC);
CREATE INDEX IF NOT EXISTS idx_apple_mail_cache_sender_email ON apple_mail_cache(sender_email);
CREATE INDEX IF NOT EXISTS idx_apple_mail_cache_account_mailbox ON apple_mail_cache(account_name, mailbox);
CREATE INDEX IF NOT EXISTS idx_apple_mail_cache_unread_received ON apple_mail_cache(unread, received_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS apple_mail_fts USING fts5(
    subject,
    sender_name,
    sender_email,
    body_preview,
    body_text,
    message_id UNINDEXED
);

CREATE TRIGGER IF NOT EXISTS apple_mail_fts_insert AFTER INSERT ON apple_mail_cache BEGIN
    INSERT INTO apple_mail_fts(subject, sender_name, sender_email, body_preview, body_text, message_id)
    VALUES (new.subject, new.sender_name, new.sender_email, new.body_preview, new.body_text, new.message_id);
END;

CREATE TRIGGER IF NOT EXISTS apple_mail_fts_update
AFTER UPDATE OF subject, sender_name, sender_email, body_preview, body_text ON apple_mail_cache BEGIN
    DELETE FROM apple_mail_fts WHERE message_id = old.message_id;
    INSERT INTO apple_mail_fts(subject, sender_name, sender_email, body_preview, body_text, message_id)
    VALUES (new.subject, new.sender_name, new.sender_email, new.body_preview, new.body_text, new.message_id);
END;

CREATE TRIGGER IF NOT EXISTS apple_mail_fts_delete AFTER DELETE ON apple_mail_cache BEGIN
    DELETE FROM apple_mail_fts WHERE message_id = old.message_id;
END;

INSERT INTO apple_mail_fts(subject, sender_name, sender_email, body_preview, body_text, message_id)
SELECT c.subject, c.sender_name, c.sender_email, c.body_preview, c.body_text, c.message_id
FROM apple_mail_cache AS c
WHERE NOT EXISTS (
    SELECT 1 FROM apple_mail_fts AS f WHERE f.message_id = c.message_id
);
