def select_export_transactions(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT t.tx_date, t.kind, c.name AS card_name, c.institution, t.currency,
           t.amount_minor, t.original_currency, t.original_amount_minor,
           cat.name AS category_name, t.note, t.source
    FROM transactions t
    JOIN pockets p ON p.id = t.pocket_id
    JOIN cards c ON c.id = p.card_id
    LEFT JOIN categories cat ON cat.id = t.category_id AND cat.workspace_id = t.workspace_id
    WHERE t.workspace_id = ? AND t.status = 'confirmed'
    ORDER BY t.tx_date, t.created_at
    """
    return sql, [workspace_id]


def select_backup_cards(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT id, name, institution, color_hex, include_in_total, sort_order, is_archived,
           match_hints
    FROM cards WHERE workspace_id = ? ORDER BY sort_order, name
    """
    return sql, [workspace_id]


def select_backup_pockets(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT p.id, p.card_id, p.currency, p.opening_balance_minor, p.is_archived
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE c.workspace_id = ? ORDER BY c.sort_order, p.created_at
    """
    return sql, [workspace_id]


def select_backup_categories(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT id, name, kind, is_archived FROM categories
    WHERE workspace_id = ? ORDER BY kind, sort_order, name
    """
    return sql, [workspace_id]


def select_backup_tags(workspace_id: str) -> tuple[str, list]:
    sql = "SELECT id, name, color_hex FROM recurring_tags WHERE workspace_id = ? ORDER BY name"
    return sql, [workspace_id]


def select_backup_recurring_items(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT id, pocket_id, category_id, name, billing_amount_minor, billing_currency,
           interval_unit, interval_count, next_due_date, auto_confirm, is_active,
           notify_days_before, metadata_json
    FROM recurring_items WHERE workspace_id = ? ORDER BY next_due_date
    """
    return sql, [workspace_id]


def select_backup_recurring_item_tags(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT it.recurring_item_id, it.tag_id
    FROM recurring_item_tags it
    JOIN recurring_items r ON r.id = it.recurring_item_id
    WHERE r.workspace_id = ?
    ORDER BY it.recurring_item_id, it.tag_id
    """
    return sql, [workspace_id]


def select_backup_transactions(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT id, pocket_id, category_id, kind, amount_minor, currency,
           original_amount_minor, original_currency, tx_date, transfer_group_id,
           recurring_id, note, status, source
    FROM transactions WHERE workspace_id = ? ORDER BY tx_date, created_at
    """
    return sql, [workspace_id]
