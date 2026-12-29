def upsert_push_subscription(
    sub_id: str,
    workspace_id: str,
    user_id: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    user_agent: str,
    max_subscriptions: int | None = None,
) -> tuple[str, list]:
    if max_subscriptions is None:
        sql = """
        INSERT INTO push_subscriptions (
            id, workspace_id, user_id, endpoint, p256dh, auth, user_agent
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, endpoint) DO UPDATE SET
            p256dh = excluded.p256dh,
            auth = excluded.auth,
            user_agent = excluded.user_agent
        WHERE push_subscriptions.workspace_id = excluded.workspace_id
        """
        return sql, [
            sub_id,
            workspace_id,
            user_id,
            endpoint,
            p256dh,
            auth,
            user_agent,
        ]
    sql = """
    INSERT INTO push_subscriptions (
        id, workspace_id, user_id, endpoint, p256dh, auth, user_agent
    )
    SELECT ?, ?, ?, ?, ?, ?, ?
    WHERE EXISTS (
        SELECT 1 FROM push_subscriptions
        WHERE workspace_id = ? AND user_id = ? AND endpoint = ?
    ) OR (
        SELECT COUNT(*) FROM push_subscriptions WHERE workspace_id = ?
    ) < ?
    ON CONFLICT(user_id, endpoint) DO UPDATE SET
        p256dh = excluded.p256dh,
        auth = excluded.auth,
        user_agent = excluded.user_agent
    WHERE push_subscriptions.workspace_id = excluded.workspace_id
    """
    return sql, [
        sub_id,
        workspace_id,
        user_id,
        endpoint,
        p256dh,
        auth,
        user_agent,
        workspace_id,
        user_id,
        endpoint,
        workspace_id,
        max_subscriptions,
    ]


def delete_push_subscription_by_endpoint(
    workspace_id: str,
    user_id: str,
    endpoint: str,
) -> tuple[str, list]:
    sql = "DELETE FROM push_subscriptions WHERE workspace_id = ? AND user_id = ? AND endpoint = ?"
    return sql, [workspace_id, user_id, endpoint]


def delete_push_subscription_by_id(sub_id: str, workspace_id: str) -> tuple[str, list]:
    sql = "DELETE FROM push_subscriptions WHERE id = ? AND workspace_id = ?"
    return sql, [sub_id, workspace_id]


def select_push_subscriptions(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT id, workspace_id, user_id, endpoint, p256dh, auth, user_agent,
           created_at, last_used_at
    FROM push_subscriptions
    WHERE workspace_id = ?
    ORDER BY created_at DESC
    """
    return sql, [workspace_id]


def count_push_subscriptions(workspace_id: str) -> tuple[str, list]:
    sql = "SELECT COUNT(*) AS count FROM push_subscriptions WHERE workspace_id = ?"
    return sql, [workspace_id]


def touch_push_subscription_last_used(sub_id: str, workspace_id: str) -> tuple[str, list]:
    sql = """
    UPDATE push_subscriptions SET last_used_at = CURRENT_TIMESTAMP
    WHERE id = ? AND workspace_id = ?
    """
    return sql, [sub_id, workspace_id]
