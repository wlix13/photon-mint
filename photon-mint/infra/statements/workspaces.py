HEALTH = "SELECT 1"

SELECT_USER_BY_EMAIL = """
    SELECT id, email, display_currency, timezone
    FROM users
    WHERE email = ?
"""

SELECT_WORKSPACE_BY_OWNER = """
    SELECT id, name, owner_user_id, inbox_token, allowed_senders_json
    FROM workspaces
    WHERE owner_user_id = ?
"""

SELECT_USER_AND_WORKSPACE_BY_EMAIL = """
    SELECT u.id AS user_id, u.email, u.display_currency, u.timezone,
           w.id AS workspace_id, w.name AS workspace_name,
           w.owner_user_id, w.inbox_token, w.allowed_senders_json
    FROM users u
    JOIN workspaces w ON w.owner_user_id = u.id
    WHERE u.email = ?
"""

SELECT_USER_AND_WORKSPACE_BY_INBOX_TOKEN = """
    SELECT u.id AS user_id, u.email, u.display_currency, u.timezone,
           w.id AS workspace_id, w.name AS workspace_name,
           w.owner_user_id, w.inbox_token, w.allowed_senders_json
    FROM workspaces w
    JOIN users u ON u.id = w.owner_user_id
    WHERE LOWER(w.inbox_token) = LOWER(?)
"""

INSERT_USER = """
    INSERT OR IGNORE INTO users (id, email)
    VALUES (?, ?)
"""

INSERT_WORKSPACE = """
    INSERT OR IGNORE INTO workspaces (id, name, owner_user_id, inbox_token)
    VALUES (?, 'Personal', ?, ?)
"""

INSERT_CATEGORY = """
    INSERT OR IGNORE INTO categories (id, workspace_id, name, kind)
    VALUES (?, ?, ?, ?)
"""

INSERT_RECURRING_TAG = """
    INSERT OR IGNORE INTO recurring_tags (id, workspace_id, name, color_hex)
    VALUES (?, ?, ?, ?)
"""

SEED_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("Food & Dining", "expense"),
    ("Groceries", "expense"),
    ("Transport", "expense"),
    ("Shopping", "expense"),
    ("Entertainment", "expense"),
    ("Subscriptions", "expense"),
    ("Infrastructure", "expense"),
    ("Utilities", "expense"),
    ("Health", "expense"),
    ("Other", "expense"),
    ("Salary", "income"),
    ("Freelance", "income"),
    ("Cashback", "income"),
    ("Other Income", "income"),
)

SEED_RECURRING_TAGS: tuple[tuple[str, str], ...] = (
    ("Subscription", "#a78bfa"),
    ("Hosting", "#38bdf8"),
    ("Domain", "#34d399"),
    ("Utility", "#fbbf24"),
)


def select_user_by_email(email: str) -> tuple[str, list]:
    return SELECT_USER_BY_EMAIL, [email]


def select_workspace_by_owner(owner_user_id: str) -> tuple[str, list]:
    return SELECT_WORKSPACE_BY_OWNER, [owner_user_id]


def select_user_and_workspace_by_email(email: str) -> tuple[str, list]:
    return SELECT_USER_AND_WORKSPACE_BY_EMAIL, [email]


def insert_user(user_id: str, email: str) -> tuple[str, list]:
    return INSERT_USER, [user_id, email]


def insert_workspace(
    workspace_id: str,
    owner_user_id: str,
    inbox_token: str,
) -> tuple[str, list]:
    return (
        INSERT_WORKSPACE,
        [
            workspace_id,
            owner_user_id,
            inbox_token,
        ],
    )


def insert_category(
    category_id: str,
    workspace_id: str,
    name: str,
    kind: str,
) -> tuple[str, list]:
    return (
        INSERT_CATEGORY,
        [
            category_id,
            workspace_id,
            name,
            kind,
        ],
    )


def insert_recurring_tag(
    tag_id: str,
    workspace_id: str,
    name: str,
    color_hex: str,
) -> tuple[str, list]:
    return (
        INSERT_RECURRING_TAG,
        [
            tag_id,
            workspace_id,
            name,
            color_hex,
        ],
    )


def select_workspaces_with_timezones() -> tuple[str, list]:
    sql = """
    SELECT w.id, u.id AS owner_user_id, u.timezone FROM workspaces w
    JOIN users u ON u.id = w.owner_user_id
    """
    return sql, []


def select_workspace_and_owner_by_inbox_token(inbox_token: str) -> tuple[str, list]:
    return SELECT_USER_AND_WORKSPACE_BY_INBOX_TOKEN, [inbox_token]


def update_workspace_allowed_senders(
    workspace_id: str,
    allowed_senders_json: str,
) -> tuple[str, list]:
    sql = "UPDATE workspaces SET allowed_senders_json = ? WHERE id = ?"
    return sql, [allowed_senders_json, workspace_id]
