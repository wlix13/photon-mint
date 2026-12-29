from .shared import TX_COLUMNS, effects_sum

RECURRING_BASE = """
    SELECT r.id, r.workspace_id, r.pocket_id, r.category_id, r.name,
           r.billing_amount_minor, r.billing_currency, r.interval_unit,
           r.interval_count, r.next_due_date, r.auto_confirm, r.is_active,
           r.notify_days_before, r.metadata_json,
           p.currency AS pocket_currency, c.name AS card_name
    FROM recurring_items r
    JOIN pockets p ON p.id = r.pocket_id
    JOIN cards c ON c.id = p.card_id
"""


def select_recurring_items(workspace_id: str, tag_id: str | None = None) -> tuple[str, list]:
    sql = RECURRING_BASE + "WHERE r.workspace_id = ?"
    params: list = [workspace_id]
    if tag_id:
        sql += (
            " AND EXISTS (SELECT 1 FROM recurring_item_tags it"
            " WHERE it.recurring_item_id = r.id AND it.tag_id = ?)"
        )
        params.append(tag_id)
    sql += " ORDER BY r.is_active DESC, r.next_due_date, r.name"
    return sql, params


def insert_recurring_item(
    item_id: str,
    workspace_id: str,
    pocket_id: str,
    category_id: str | None,
    name: str,
    billing_amount_minor: int,
    billing_currency: str,
    interval_unit: str,
    interval_count: int,
    next_due_date: str,
    auto_confirm: bool,
    metadata_json: str,
    notify_days_before: int | None = None,
) -> tuple[str, list]:
    sql = """
    INSERT INTO recurring_items (
        id, workspace_id, pocket_id, category_id, name, billing_amount_minor,
        billing_currency, interval_unit, interval_count, next_due_date,
        auto_confirm, is_active, notify_days_before, metadata_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
    """
    return sql, [
        item_id,
        workspace_id,
        pocket_id,
        category_id,
        name,
        billing_amount_minor,
        billing_currency,
        interval_unit,
        interval_count,
        next_due_date,
        int(auto_confirm),
        notify_days_before,
        metadata_json,
    ]


def update_recurring_item(
    item_id: str,
    workspace_id: str,
    pocket_id: str,
    category_id: str | None,
    name: str,
    billing_amount_minor: int,
    billing_currency: str,
    interval_unit: str,
    interval_count: int,
    next_due_date: str,
    auto_confirm: bool,
    is_active: bool,
    metadata_json: str,
    notify_days_before: int | None = None,
) -> tuple[str, list]:
    sql = """
    UPDATE recurring_items
    SET pocket_id = ?, category_id = ?, name = ?, billing_amount_minor = ?,
        billing_currency = ?, interval_unit = ?, interval_count = ?,
        next_due_date = ?, auto_confirm = ?, is_active = ?,
        notify_days_before = ?, metadata_json = ?
    WHERE id = ? AND workspace_id = ?
    """
    return sql, [
        pocket_id,
        category_id,
        name,
        billing_amount_minor,
        billing_currency,
        interval_unit,
        interval_count,
        next_due_date,
        int(auto_confirm),
        int(is_active),
        notify_days_before,
        metadata_json,
        item_id,
        workspace_id,
    ]


def recurring_item_referenced(item_id: str) -> tuple[str, list]:
    sql = "SELECT 1 FROM transactions WHERE recurring_id = ? LIMIT 1"
    return sql, [item_id]


def select_recurring_id(item_id: str, workspace_id: str) -> tuple[str, list]:
    sql = "SELECT id FROM recurring_items WHERE id = ? AND workspace_id = ?"
    return sql, [item_id, workspace_id]


def update_recurring_auto_confirm(
    item_id: str,
    workspace_id: str,
    auto_confirm: bool,
) -> tuple[str, list]:
    sql = "UPDATE recurring_items SET auto_confirm = ? WHERE id = ? AND workspace_id = ?"
    return sql, [int(auto_confirm), item_id, workspace_id]


def select_referenced_recurring_ids(workspace_id: str) -> tuple[str, list]:
    sql = (
        "SELECT DISTINCT recurring_id FROM transactions"
        " WHERE workspace_id = ? AND recurring_id IS NOT NULL"
    )
    return sql, [workspace_id]


def update_recurring_active(
    item_id: str,
    workspace_id: str,
    is_active: bool,
) -> tuple[str, list]:
    sql = """
    UPDATE recurring_items
    SET is_active = ?
    WHERE id = ? AND workspace_id = ?
      AND (
          ? = 0
          OR EXISTS (
              SELECT 1 FROM pockets p
              JOIN cards c ON c.id = p.card_id
              WHERE p.id = recurring_items.pocket_id
                AND c.workspace_id = ?
                AND p.is_archived = 0
                AND c.is_archived = 0
          )
      )
    """
    return sql, [
        int(is_active),
        item_id,
        workspace_id,
        int(is_active),
        workspace_id,
    ]


def deactivate_recurring_item(item_id: str, workspace_id: str) -> tuple[str, list]:
    sql = "UPDATE recurring_items SET is_active = 0 WHERE id = ? AND workspace_id = ?"
    return sql, [item_id, workspace_id]


def delete_recurring_item(item_id: str, workspace_id: str) -> tuple[str, list]:
    sql = "DELETE FROM recurring_items WHERE id = ? AND workspace_id = ?"
    return sql, [item_id, workspace_id]


def select_item_tags(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT it.recurring_item_id, t.id AS tag_id, t.name, t.color_hex
    FROM recurring_item_tags it
    JOIN recurring_tags t ON t.id = it.tag_id
    WHERE t.workspace_id = ?
    """
    return sql, [workspace_id]


def insert_item_tag(item_id: str, tag_id: str, workspace_id: str) -> tuple[str, list]:
    sql = """
    INSERT OR IGNORE INTO recurring_item_tags (recurring_item_id, tag_id)
    SELECT r.id, t.id
    FROM recurring_items r
    JOIN recurring_tags t ON t.workspace_id = r.workspace_id
    WHERE r.id = ? AND t.id = ? AND r.workspace_id = ?
    """
    return sql, [item_id, tag_id, workspace_id]


def delete_item_tags(item_id: str, workspace_id: str) -> tuple[str, list]:
    sql = """
    DELETE FROM recurring_item_tags
    WHERE recurring_item_id = ?
      AND recurring_item_id IN (SELECT id FROM recurring_items WHERE workspace_id = ?)
    """
    return sql, [item_id, workspace_id]


def select_due_recurring_items(workspace_id: str, workspace_today: str) -> tuple[str, list]:
    sql = (
        RECURRING_BASE
        + """
    WHERE r.workspace_id = ? AND r.is_active = 1 AND r.next_due_date <= ?
      AND p.is_archived = 0 AND c.is_archived = 0
    ORDER BY r.next_due_date, r.id
    """
    )
    return sql, [workspace_id, workspace_today]


def select_upcoming_recurring_for_notification(
    workspace_id: str,
    workspace_today: str,
) -> tuple[str, list]:
    sql = (
        RECURRING_BASE
        + """
    WHERE r.workspace_id = ? AND r.is_active = 1 AND r.notify_days_before IS NOT NULL
      AND p.is_archived = 0 AND c.is_archived = 0
      AND r.next_due_date > ?
      AND r.next_due_date <= date(?, '+' || r.notify_days_before || ' days')
      AND (r.last_notified_due_date IS NULL OR r.last_notified_due_date != r.next_due_date)
    ORDER BY r.next_due_date, r.id
    """
    )
    return sql, [workspace_id, workspace_today, workspace_today]


def update_recurring_last_notified(
    item_id: str,
    workspace_id: str,
    due_date: str,
) -> tuple[str, list]:
    sql = """
    UPDATE recurring_items SET last_notified_due_date = ?
    WHERE id = ? AND workspace_id = ?
    """
    return sql, [due_date, item_id, workspace_id]


def update_recurring_due(
    item_id: str,
    workspace_id: str,
    new_due: str,
) -> tuple[str, list]:
    sql = """
    UPDATE recurring_items SET next_due_date = ?
    WHERE id = ? AND workspace_id = ?
    """
    return sql, [
        new_due,
        item_id,
        workspace_id,
    ]


def update_recurring_due_if_recorded(
    item_id: str,
    workspace_id: str,
    tx_date: str,
    new_due: str,
) -> tuple[str, list]:
    sql = """
    UPDATE recurring_items SET next_due_date = ?
    WHERE id = ? AND workspace_id = ?
      AND EXISTS (
          SELECT 1 FROM transactions
          WHERE recurring_id = ? AND tx_date = ?
            AND source = 'recurring' AND workspace_id = ?
      )
    """
    return sql, [
        new_due,
        item_id,
        workspace_id,
        item_id,
        tx_date,
        workspace_id,
    ]


def insert_recurring_expense(
    tx_id: str,
    item_id: str,
    workspace_id: str,
    category_id: str | None,
    amount_minor: int,
    original_amount_minor: int | None,
    original_currency: str | None,
    tx_date: str,
    note: str,
) -> tuple[str, list]:
    sql = f"""
    INSERT INTO transactions ({TX_COLUMNS})
    SELECT ?, ?, w.owner_user_id, p.id, ?, 'expense', ?, p.currency,
           ?, ?, ?, NULL, ?, ?, 'confirmed', 'recurring'
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    JOIN workspaces w ON w.id = c.workspace_id
    WHERE p.id = (SELECT pocket_id FROM recurring_items WHERE id = ?)
      AND c.workspace_id = ?
      AND p.is_archived = 0 AND c.is_archived = 0
      AND p.opening_balance_minor + {effects_sum("p.id")} - ? >= 0
    """
    return sql, [
        tx_id,
        workspace_id,
        category_id,
        amount_minor,
        original_amount_minor,
        original_currency,
        tx_date,
        item_id,
        note,
        item_id,
        workspace_id,
        amount_minor,
    ]


def insert_recurring_pending_expense(
    tx_id: str,
    item_id: str,
    workspace_id: str,
    category_id: str | None,
    amount_minor: int,
    original_amount_minor: int | None,
    original_currency: str | None,
    tx_date: str,
    note: str,
) -> tuple[str, list]:
    sql = f"""
    INSERT INTO transactions ({TX_COLUMNS})
    SELECT ?, ?, w.owner_user_id, p.id, ?, 'expense', ?, p.currency,
           ?, ?, ?, NULL, ?, ?, 'pending', 'recurring'
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    JOIN workspaces w ON w.id = c.workspace_id
    WHERE p.id = (SELECT pocket_id FROM recurring_items WHERE id = ?)
      AND c.workspace_id = ?
      AND p.is_archived = 0 AND c.is_archived = 0
    """
    return sql, [
        tx_id,
        workspace_id,
        category_id,
        amount_minor,
        original_amount_minor,
        original_currency,
        tx_date,
        item_id,
        note,
        item_id,
        workspace_id,
    ]


def select_pending_transactions(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT t.id, t.kind, t.amount_minor, t.currency, t.original_amount_minor,
           t.original_currency, t.tx_date, t.note, t.status, t.source,
           t.transfer_group_id, t.recurring_id, t.category_id,
           c.name AS card_name, p.id AS pocket_id
    FROM transactions t
    JOIN pockets p ON p.id = t.pocket_id
    JOIN cards c ON c.id = p.card_id
    WHERE t.workspace_id = ? AND t.status = 'pending'
    ORDER BY t.tx_date, t.created_at
    """
    return sql, [workspace_id]


def confirm_pending_transaction(
    tx_id: str,
    workspace_id: str,
    amount_minor: int,
    pocket_id: str,
    tx_date: str,
    category_id: str | None,
    note: str,
    kind: str = "expense",
) -> tuple[str, list]:
    sql = f"""
    UPDATE transactions
    SET status = 'confirmed',
        kind = ?,
        amount_minor = ?,
        pocket_id = ?,
        currency = (SELECT pc.currency FROM pockets pc WHERE pc.id = ?),
        original_amount_minor = CASE
            WHEN original_currency = (SELECT pc.currency FROM pockets pc WHERE pc.id = ?)
            THEN NULL
            ELSE original_amount_minor
        END,
        original_currency = CASE
            WHEN original_currency = (SELECT pc.currency FROM pockets pc WHERE pc.id = ?)
            THEN NULL
            ELSE original_currency
        END,
        tx_date = ?,
        category_id = ?,
        note = ?
    WHERE id = ? AND workspace_id = ? AND status = 'pending'
      AND ? IN ('expense', 'income')
      AND EXISTS (
          SELECT 1 FROM pockets p
          JOIN cards c ON c.id = p.card_id
          WHERE p.id = ?
            AND c.workspace_id = ?
            AND p.is_archived = 0 AND c.is_archived = 0
            AND (? = 'income' OR p.opening_balance_minor + {effects_sum("p.id")} - ? >= 0)
      )
    """
    return sql, [
        kind,
        amount_minor,
        pocket_id,
        pocket_id,
        pocket_id,
        pocket_id,
        tx_date,
        category_id,
        note,
        tx_id,
        workspace_id,
        kind,
        pocket_id,
        workspace_id,
        kind,
        amount_minor,
    ]


def skip_pending_transaction(tx_id: str, workspace_id: str) -> tuple[str, list]:
    sql = "DELETE FROM transactions WHERE id = ? AND workspace_id = ? AND status = 'pending'"
    return sql, [tx_id, workspace_id]


def cancel_recurring_pending(tx_id: str, workspace_id: str) -> list[tuple[str, list]]:
    # Deactivate first so subquery reads pending row removed by delete.
    deactivate_sql = """
    UPDATE recurring_items SET is_active = 0
    WHERE id = (
        SELECT recurring_id FROM transactions
        WHERE id = ? AND workspace_id = ? AND status = 'pending'
    )
      AND workspace_id = ?
    """
    delete_sql = "DELETE FROM transactions WHERE id = ? AND workspace_id = ? AND status = 'pending'"
    return [
        (
            deactivate_sql,
            [
                tx_id,
                workspace_id,
                workspace_id,
            ],
        ),
        (delete_sql, [tx_id, workspace_id]),
    ]
