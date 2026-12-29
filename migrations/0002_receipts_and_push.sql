ALTER TABLE cards ADD COLUMN match_hints TEXT NOT NULL DEFAULT '';
ALTER TABLE workspaces ADD COLUMN allowed_senders_json TEXT NOT NULL DEFAULT '[]';

ALTER TABLE processed_emails ADD COLUMN status TEXT NOT NULL DEFAULT 'parsed'
    CHECK (status IN ('parsed', 'ignored', 'failed'));
ALTER TABLE processed_emails ADD COLUMN reason TEXT NOT NULL DEFAULT '';
ALTER TABLE processed_emails ADD COLUMN tx_id TEXT REFERENCES transactions(id) ON DELETE SET NULL;
ALTER TABLE processed_emails ADD COLUMN extracted_json TEXT NOT NULL DEFAULT '{}';

CREATE INDEX idx_processed_emails_ws_time
    ON processed_emails(workspace_id, processed_at DESC);
CREATE INDEX idx_processed_emails_tx
    ON processed_emails(tx_id) WHERE tx_id IS NOT NULL;

CREATE TABLE push_subscriptions (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    endpoint TEXT NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_used_at TEXT,
    UNIQUE(user_id, endpoint)
);

CREATE INDEX idx_push_subs_ws ON push_subscriptions(workspace_id);
