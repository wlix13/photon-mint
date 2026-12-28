from .shared import KIND_SIGN, TX_COLUMNS, effects_sum


def select_transaction(tx_id: str, workspace_id: str) -> tuple[str, list]:
    sql = f"SELECT {TX_COLUMNS} FROM transactions WHERE id = ? AND workspace_id = ?"
    return sql, [tx_id, workspace_id]


def select_transfer_pair(group_id: str, workspace_id: str) -> tuple[str, list]:
    sql = f"""
    SELECT {TX_COLUMNS} FROM transactions
    WHERE transfer_group_id = ? AND workspace_id = ?
    ORDER BY kind
    """
    return sql, [group_id, workspace_id]


def select_transfer_in_pocket(group_id: str, workspace_id: str) -> tuple[str, list]:
    sql = (
        "SELECT pocket_id FROM transactions"
        " WHERE transfer_group_id = ? AND kind = 'transfer_in' AND workspace_id = ?"
    )
    return sql, [group_id, workspace_id]


def insert_expense(
    tx_id: str,
    workspace_id: str,
    user_id: str,
    category_id: str | None,
    amount_minor: int,
    pocket_id: str,
    original_amount_minor: int | None,
    original_currency: str | None,
    tx_date: str,
    note: str,
    source: str,
) -> tuple[str, list]:
    sql = f"""
    INSERT INTO transactions ({TX_COLUMNS})
    SELECT ?, ?, ?, p.id, ?, 'expense', ?, p.currency, ?, ?, ?, NULL, NULL, ?, 'confirmed', ?
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE p.id = ? AND c.workspace_id = ? AND p.is_archived = 0 AND c.is_archived = 0
      AND p.opening_balance_minor + {effects_sum("p.id")} - ? >= 0
    """
    params = [
        tx_id,
        workspace_id,
        user_id,
        category_id,
        amount_minor,
        original_amount_minor,
        original_currency,
        tx_date,
        note,
        source,
        pocket_id,
        workspace_id,
        amount_minor,
    ]
    return sql, params


def insert_income(
    tx_id: str,
    workspace_id: str,
    user_id: str,
    category_id: str | None,
    amount_minor: int,
    pocket_id: str,
    tx_date: str,
    note: str,
    source: str,
) -> tuple[str, list]:
    sql = f"""
    INSERT INTO transactions ({TX_COLUMNS})
    SELECT ?, ?, ?, p.id, ?, 'income', ?, p.currency, NULL, NULL, ?, NULL, NULL, ?, 'confirmed', ?
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE p.id = ? AND c.workspace_id = ? AND p.is_archived = 0 AND c.is_archived = 0
    """
    params = [
        tx_id,
        workspace_id,
        user_id,
        category_id,
        amount_minor,
        tx_date,
        note,
        source,
        pocket_id,
        workspace_id,
    ]
    return sql, params


def insert_transfer(
    tx_id_out: str,
    tx_id_in: str,
    group_id: str,
    workspace_id: str,
    user_id: str,
    source_pocket_id: str,
    dest_pocket_id: str,
    out_amount_minor: int,
    in_amount_minor: int,
    tx_date: str,
    note: str,
) -> tuple[str, list]:
    # Both legs repeat combined source and dest guard so 0 or 2 rows insert.
    guard = f"""
        EXISTS (
            SELECT 1 FROM pockets ps
            JOIN cards cs ON cs.id = ps.card_id
            WHERE ps.id = ? AND cs.workspace_id = ? AND ps.is_archived = 0 AND cs.is_archived = 0
              AND ps.opening_balance_minor + {effects_sum("ps.id")} - ? >= 0
        )
        AND EXISTS (
            SELECT 1 FROM pockets pd
            JOIN cards cd ON cd.id = pd.card_id
            WHERE pd.id = ? AND cd.workspace_id = ? AND pd.is_archived = 0 AND cd.is_archived = 0
              AND pd.id != ?
        )
    """
    sql = f"""
    INSERT INTO transactions ({TX_COLUMNS})
    SELECT ?, ?, ?, p.id, NULL, 'transfer_out', ?, p.currency,
           NULL, NULL, ?, ?, NULL, ?, 'confirmed', 'web'
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE p.id = ? AND c.workspace_id = ? AND p.is_archived = 0 AND c.is_archived = 0
      AND {guard}
    UNION ALL
    SELECT ?, ?, ?, p.id, NULL, 'transfer_in', ?, p.currency,
           NULL, NULL, ?, ?, NULL, ?, 'confirmed', 'web'
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE p.id = ? AND c.workspace_id = ? AND p.is_archived = 0 AND c.is_archived = 0
      AND {guard}
    """
    guard_params = [
        source_pocket_id,
        workspace_id,
        out_amount_minor,
        dest_pocket_id,
        workspace_id,
        source_pocket_id,
    ]
    params = [
        tx_id_out,
        workspace_id,
        user_id,
        out_amount_minor,
        tx_date,
        group_id,
        note,
        source_pocket_id,
        workspace_id,
        *guard_params,
        tx_id_in,
        workspace_id,
        user_id,
        in_amount_minor,
        tx_date,
        group_id,
        note,
        dest_pocket_id,
        workspace_id,
        *guard_params,
    ]
    return sql, params


def edit_transaction(
    tx_id: str,
    workspace_id: str,
    new_amount_minor: int,
    new_pocket_id: str,
    new_tx_date: str,
    new_category_id: str | None,
    new_note: str,
    kind: str,
    original_amount_minor: int | None = None,
    original_currency: str | None = None,
) -> tuple[str, list]:
    sign = KIND_SIGN[kind]
    excl = effects_sum(
        "transactions.pocket_id",
        exclusion=" AND t.id != ?",
    )
    incl = effects_sum("p.id")
    target_valid = """EXISTS (
        SELECT 1 FROM pockets pt
        JOIN cards ct ON ct.id = pt.card_id
        WHERE pt.id = ? AND ct.workspace_id = ? AND pt.is_archived = 0 AND ct.is_archived = 0
    )"""
    sql = f"""
    UPDATE transactions
    SET amount_minor = ?, pocket_id = ?,
        currency = (SELECT pc.currency FROM pockets pc WHERE pc.id = ?),
        original_amount_minor = ?, original_currency = ?,
        tx_date = ?, category_id = ?, note = ?
    WHERE id = ? AND workspace_id = ? AND transfer_group_id IS NULL
    AND {target_valid}
    AND (
        status = 'pending'
        OR (
            pocket_id = ?
            AND (SELECT p.opening_balance_minor + {excl}
                 FROM pockets p WHERE p.id = transactions.pocket_id) {sign} ? >= 0
        )
        OR (
            pocket_id != ?
            AND (SELECT p.opening_balance_minor + {excl}
                 FROM pockets p WHERE p.id = transactions.pocket_id) >= 0
            AND (SELECT p.opening_balance_minor + {incl}
                 FROM pockets p WHERE p.id = ?) {sign} ? >= 0
        )
    )
    """
    params = [
        new_amount_minor,
        new_pocket_id,
        new_pocket_id,
        original_amount_minor,
        original_currency,
        new_tx_date,
        new_category_id,
        new_note,
        tx_id,
        workspace_id,
        new_pocket_id,
        workspace_id,
        new_pocket_id,
        tx_id,
        new_amount_minor,
        new_pocket_id,
        tx_id,
        new_pocket_id,
        new_amount_minor,
    ]
    return sql, params


def edit_transfer_pair(
    group_id: str,
    workspace_id: str,
    out_amount_minor: int,
    in_amount_minor: int,
    tx_date: str,
    note: str,
) -> tuple[str, list]:
    # Applies only when neither leg balance goes negative.
    leg_excl = effects_sum(
        "t2.pocket_id",
        exclusion=" AND t.id != t2.id",
    )
    sql = f"""
    UPDATE transactions
    SET amount_minor = CASE WHEN kind = 'transfer_out' THEN ? ELSE ? END,
        tx_date = ?, note = ?
    WHERE transfer_group_id = ? AND workspace_id = ?
    AND (
        (SELECT COUNT(*) FROM transactions
         WHERE transfer_group_id = ? AND workspace_id = ?) = 2
        AND NOT EXISTS (
            SELECT 1
            FROM transactions t2
            JOIN pockets p2 ON p2.id = t2.pocket_id
            WHERE t2.transfer_group_id = ? AND t2.workspace_id = ?
              AND p2.opening_balance_minor
                  + {leg_excl}
                  + CASE WHEN t2.kind = 'transfer_out' THEN -? ELSE ? END < 0
        )
    )
    """
    return sql, [
        out_amount_minor,
        in_amount_minor,
        tx_date,
        note,
        group_id,
        workspace_id,
        group_id,
        workspace_id,
        group_id,
        workspace_id,
        out_amount_minor,
        in_amount_minor,
    ]


def delete_transaction(tx_id: str, workspace_id: str) -> tuple[str, list]:
    excl = effects_sum(
        "transactions.pocket_id",
        exclusion=" AND t.id != transactions.id",
    )
    sql = f"""
    DELETE FROM transactions
    WHERE id = ? AND workspace_id = ? AND transfer_group_id IS NULL
    AND (
        status = 'pending'
        OR (SELECT p.opening_balance_minor + {excl}
            FROM pockets p WHERE p.id = transactions.pocket_id) >= 0
    )
    """
    return sql, [tx_id, workspace_id]


def delete_transfer_pair(group_id: str, workspace_id: str) -> tuple[str, list]:
    # Deletes both legs only when neither leg balance goes negative.
    leg_excl = effects_sum(
        "t2.pocket_id",
        exclusion=" AND t.id != t2.id",
    )
    sql = f"""
    DELETE FROM transactions
    WHERE transfer_group_id = ? AND workspace_id = ?
    AND NOT EXISTS (
        SELECT 1
        FROM transactions t2
        JOIN pockets p2 ON p2.id = t2.pocket_id
        WHERE t2.transfer_group_id = ? AND t2.workspace_id = ?
          AND p2.opening_balance_minor + {leg_excl} < 0
    )
    """
    return sql, [
        group_id,
        workspace_id,
        group_id,
        workspace_id,
    ]


def insert_adjustment(
    tx_id: str,
    workspace_id: str,
    user_id: str,
    pocket_id: str,
    delta_minor: int,
    tx_date: str,
    note: str,
) -> tuple[str, list]:
    sql = f"""
    INSERT INTO transactions ({TX_COLUMNS})
    SELECT ?, ?, ?, p.id, NULL, 'adjustment', ?, p.currency,
           NULL, NULL, ?, NULL, NULL, ?, 'confirmed', 'web'
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE p.id = ? AND c.workspace_id = ? AND p.is_archived = 0 AND c.is_archived = 0
      AND p.opening_balance_minor + {effects_sum("p.id")} + ? >= 0
    """
    params = [
        tx_id,
        workspace_id,
        user_id,
        delta_minor,
        tx_date,
        note,
        pocket_id,
        workspace_id,
        delta_minor,
    ]
    return sql, params


def select_recent_transactions(workspace_id: str, limit: int) -> tuple[str, list]:
    sql = """
    SELECT t.id, t.kind, t.amount_minor, t.currency, t.original_amount_minor,
           t.original_currency, t.tx_date, t.note, t.status, t.source,
           t.transfer_group_id, c.name AS card_name, p.id AS pocket_id,
           cat.name AS category_name
    FROM transactions t
    JOIN pockets p ON p.id = t.pocket_id
    JOIN cards c ON c.id = p.card_id
    LEFT JOIN categories cat ON cat.id = t.category_id AND cat.workspace_id = t.workspace_id
    WHERE t.workspace_id = ? AND t.status = 'confirmed'
    ORDER BY t.tx_date DESC, t.created_at DESC
    LIMIT ?
    """
    return sql, [workspace_id, limit]


def select_transactions(
    workspace_id: str,
    date_from: str,
    date_to: str,
    pocket_id: str | None = None,
    category_id: str | None = None,
    kind: str | None = None,
    search: str | None = None,
    card_id: str | None = None,
    limit: int = 200,
) -> tuple[str, list]:
    clauses = [
        "t.workspace_id = ?",
        "t.tx_date >= ?",
        "t.tx_date <= ?",
    ]
    params: list = [
        workspace_id,
        date_from,
        date_to,
    ]
    if pocket_id:
        clauses.append("t.pocket_id = ?")
        params.append(pocket_id)
    if category_id:
        clauses.append("t.category_id = ?")
        params.append(category_id)
    if kind:
        if kind == "transfer":
            clauses.append("t.kind IN ('transfer_out', 'transfer_in')")
        else:
            clauses.append("t.kind = ?")
            params.append(kind)
    if card_id:
        clauses.append("p.card_id = ?")
        params.append(card_id)
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("(t.note LIKE ? ESCAPE '\\')")
        params.append(f"%{escaped}%")
    sql = f"""
    SELECT t.id, t.kind, t.amount_minor, t.currency, t.original_amount_minor,
           t.original_currency, t.tx_date, t.note, t.status, t.source,
           t.transfer_group_id, c.name AS card_name, p.id AS pocket_id,
           cat.name AS category_name
    FROM transactions t
    JOIN pockets p ON p.id = t.pocket_id
    JOIN cards c ON c.id = p.card_id
    LEFT JOIN categories cat ON cat.id = t.category_id AND cat.workspace_id = t.workspace_id
    WHERE {" AND ".join(clauses)}
    ORDER BY t.tx_date DESC, t.created_at DESC
    LIMIT ?
    """
    params.append(limit)
    return sql, params


def select_month_rows(
    workspace_id: str,
    date_from: str,
    date_to: str,
) -> tuple[str, list]:
    sql = """
    SELECT kind, amount_minor, currency, tx_date FROM transactions
    WHERE workspace_id = ? AND status = 'confirmed'
      AND tx_date >= ? AND tx_date <= ?
      AND kind IN ('expense', 'income')
    ORDER BY tx_date
    """
    return sql, [
        workspace_id,
        date_from,
        date_to,
    ]
