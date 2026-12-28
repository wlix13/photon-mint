PRAGMA foreign_keys = ON;

CREATE TABLE users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    display_currency TEXT NOT NULL DEFAULT 'USD',
    timezone TEXT NOT NULL DEFAULT 'UTC',
    telegram_chat_id TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner_user_id TEXT NOT NULL UNIQUE REFERENCES users(id),
    inbox_token TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE categories (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('expense', 'income', 'both')),
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    UNIQUE(workspace_id, name)
);

CREATE TABLE cards (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL,
    institution TEXT NOT NULL DEFAULT '',
    color_hex TEXT NOT NULL DEFAULT '#38bdf8',
    include_in_total INTEGER NOT NULL DEFAULT 1 CHECK (include_in_total IN (0, 1)),
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE pockets (
    id TEXT PRIMARY KEY,
    card_id TEXT NOT NULL REFERENCES cards(id),
    currency TEXT NOT NULL,
    opening_balance_minor INTEGER NOT NULL DEFAULT 0 CHECK (opening_balance_minor >= 0),
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE recurring_tags (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL,
    color_hex TEXT NOT NULL DEFAULT '#38bdf8',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(workspace_id, name)
);

CREATE TABLE recurring_items (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    pocket_id TEXT NOT NULL REFERENCES pockets(id),
    category_id TEXT REFERENCES categories(id),
    name TEXT NOT NULL,
    billing_amount_minor INTEGER NOT NULL DEFAULT 0 CHECK (billing_amount_minor >= 0),
    billing_currency TEXT NOT NULL,
    interval_unit TEXT NOT NULL CHECK (interval_unit IN ('month', 'year')),
    interval_count INTEGER NOT NULL DEFAULT 1 CHECK (interval_count >= 1),
    next_due_date TEXT NOT NULL,
    auto_confirm INTEGER NOT NULL DEFAULT 0 CHECK (auto_confirm IN (0, 1)),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    notify_days_before INTEGER CHECK (notify_days_before IS NULL OR notify_days_before >= 0),
    last_notified_due_date TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (auto_confirm = 0 OR billing_amount_minor > 0)
);

CREATE TABLE recurring_item_tags (
    recurring_item_id TEXT NOT NULL REFERENCES recurring_items(id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES recurring_tags(id) ON DELETE CASCADE,
    PRIMARY KEY (recurring_item_id, tag_id)
);

CREATE TABLE transactions (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    created_by_user_id TEXT NOT NULL REFERENCES users(id),
    pocket_id TEXT NOT NULL REFERENCES pockets(id),
    category_id TEXT REFERENCES categories(id),
    kind TEXT NOT NULL CHECK (
        kind IN ('expense', 'income', 'transfer_out', 'transfer_in', 'adjustment')
    ),
    amount_minor INTEGER NOT NULL,
    currency TEXT NOT NULL,
    original_amount_minor INTEGER CHECK (original_amount_minor IS NULL OR original_amount_minor > 0),
    original_currency TEXT,
    tx_date TEXT NOT NULL,
    transfer_group_id TEXT,
    recurring_id TEXT REFERENCES recurring_items(id),
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'pending')),
    source TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web', 'recurring', 'email', 'telegram')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        (status = 'confirmed' AND kind = 'adjustment' AND amount_minor != 0)
        OR (status = 'confirmed' AND kind != 'adjustment' AND amount_minor > 0)
        OR (status = 'pending' AND amount_minor >= 0)
    ),
    CHECK ((original_amount_minor IS NULL) = (original_currency IS NULL))
);

CREATE TABLE fx_rates (
    rate_date TEXT NOT NULL,
    quote_currency TEXT NOT NULL,
    rate_per_usd REAL NOT NULL CHECK (rate_per_usd > 0),
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (rate_date, quote_currency)
);

CREATE TABLE processed_emails (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    message_id TEXT NOT NULL,
    sender TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (workspace_id, message_id)
);

CREATE UNIQUE INDEX idx_pockets_card_currency_active ON pockets(card_id, currency) WHERE is_archived = 0;
CREATE INDEX idx_categories_ws ON categories(workspace_id, is_archived, sort_order);
CREATE INDEX idx_cards_ws ON cards(workspace_id, is_archived, sort_order);
CREATE INDEX idx_pockets_card ON pockets(card_id, is_archived);
CREATE INDEX idx_tags_ws ON recurring_tags(workspace_id, name);
CREATE INDEX idx_recurring_item_tags_tag ON recurring_item_tags(tag_id);
CREATE INDEX idx_tx_ws_status_date ON transactions(workspace_id, status, tx_date DESC, created_at DESC);
CREATE INDEX idx_tx_pocket ON transactions(pocket_id, status);
CREATE INDEX idx_tx_transfer_group ON transactions(transfer_group_id);
CREATE INDEX idx_tx_recurring ON transactions(recurring_id);
CREATE UNIQUE INDEX idx_tx_recurring_due ON transactions(recurring_id, tx_date) WHERE source = 'recurring';
CREATE INDEX idx_recurring_due ON recurring_items(is_active, next_due_date);
CREATE INDEX idx_recurring_ws ON recurring_items(workspace_id, is_active, next_due_date);
CREATE INDEX idx_fx_currency_date ON fx_rates(quote_currency, rate_date DESC);
