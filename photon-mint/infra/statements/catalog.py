def select_categories(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT id, name, kind FROM categories
    WHERE workspace_id = ? AND is_archived = 0
    ORDER BY kind, sort_order, name
    """
    return sql, [workspace_id]


def select_archived_categories(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT c.id, c.name, c.kind,
           (SELECT COUNT(*) FROM transactions t WHERE t.category_id = c.id) AS tx_count,
           (SELECT COUNT(*) FROM recurring_items r WHERE r.category_id = c.id)
               AS recurring_count
    FROM categories c
    WHERE c.workspace_id = ? AND c.is_archived = 1
    ORDER BY c.kind, c.sort_order, c.name
    """
    return sql, [workspace_id]


def select_category_usage(category_id: str, workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT c.is_archived,
           (SELECT COUNT(*) FROM transactions t WHERE t.category_id = c.id) AS tx_count,
           (SELECT COUNT(*) FROM recurring_items r WHERE r.category_id = c.id) AS recurring_count
    FROM categories c
    WHERE c.id = ? AND c.workspace_id = ?
    """
    return sql, [category_id, workspace_id]


def delete_category(category_id: str, workspace_id: str) -> tuple[str, list]:
    sql = """
    DELETE FROM categories
    WHERE id = ? AND workspace_id = ? AND is_archived = 1
      AND NOT EXISTS (SELECT 1 FROM transactions WHERE category_id = categories.id)
      AND NOT EXISTS (SELECT 1 FROM recurring_items WHERE category_id = categories.id)
    """
    return sql, [category_id, workspace_id]


def update_user_preferences(
    user_id: str,
    display_currency: str,
    timezone: str,
) -> tuple[str, list]:
    sql = "UPDATE users SET display_currency = ?, timezone = ? WHERE id = ?"
    return sql, [
        display_currency,
        timezone,
        user_id,
    ]


def insert_category_strict(
    category_id: str,
    workspace_id: str,
    name: str,
    kind: str,
) -> tuple[str, list]:
    sql = "INSERT INTO categories (id, workspace_id, name, kind) VALUES (?, ?, ?, ?)"
    return sql, [
        category_id,
        workspace_id,
        name,
        kind,
    ]


def update_category(
    category_id: str,
    workspace_id: str,
    name: str,
    kind: str,
    is_archived: bool,
) -> tuple[str, list]:
    sql = """
    UPDATE categories
    SET name = ?, kind = ?, is_archived = ?
    WHERE id = ? AND workspace_id = ?
    """
    return sql, [
        name,
        kind,
        int(is_archived),
        category_id,
        workspace_id,
    ]


def insert_tag(
    tag_id: str,
    workspace_id: str,
    name: str,
    color_hex: str,
) -> tuple[str, list]:
    sql = "INSERT INTO recurring_tags (id, workspace_id, name, color_hex) VALUES (?, ?, ?, ?)"
    return sql, [
        tag_id,
        workspace_id,
        name,
        color_hex,
    ]


def update_tag(
    tag_id: str,
    workspace_id: str,
    name: str,
    color_hex: str,
) -> tuple[str, list]:
    sql = """
    UPDATE recurring_tags SET name = ?, color_hex = ?
    WHERE id = ? AND workspace_id = ?
    """
    return sql, [
        name,
        color_hex,
        tag_id,
        workspace_id,
    ]


def delete_tag(tag_id: str, workspace_id: str) -> tuple[str, list]:
    sql = "DELETE FROM recurring_tags WHERE id = ? AND workspace_id = ?"
    return sql, [tag_id, workspace_id]


def select_tags(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT id, name, color_hex FROM recurring_tags
    WHERE workspace_id = ?
    ORDER BY name
    """
    return sql, [workspace_id]
