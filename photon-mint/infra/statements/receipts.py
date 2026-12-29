from .shared import TX_COLUMNS


def select_processed_email(workspace_id: str, message_id: str) -> tuple[str, list]:
    sql = """
    SELECT status, reason, tx_id
    FROM processed_emails
    WHERE workspace_id = ? AND message_id = ?
    """
    return sql, [workspace_id, message_id]


def upsert_processed_email_only(
    workspace_id: str,
    message_id: str,
    sender: str,
    subject: str,
    status: str,
    reason: str,
    extracted_json: str = "{}",
) -> tuple[str, list]:
    sql = """
    INSERT INTO processed_emails (
        workspace_id, message_id, sender, subject, status, reason, tx_id, extracted_json
    ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
    ON CONFLICT(workspace_id, message_id) DO UPDATE SET
        sender = excluded.sender,
        subject = excluded.subject,
        processed_at = CURRENT_TIMESTAMP,
        status = excluded.status,
        reason = excluded.reason,
        tx_id = NULL,
        extracted_json = excluded.extracted_json
    WHERE processed_emails.status = 'failed'
    """
    return sql, [
        workspace_id,
        message_id,
        sender,
        subject,
        status,
        reason,
        extracted_json,
    ]


def insert_email_pending_transaction(
    tx_id: str,
    workspace_id: str,
    user_id: str,
    pocket_id: str,
    category_id: str | None,
    kind: str,
    amount_minor: int,
    original_amount_minor: int | None,
    original_currency: str | None,
    tx_date: str,
    note: str,
    message_id: str,
) -> tuple[str, list]:
    sql = f"""
    INSERT INTO transactions ({TX_COLUMNS})
    SELECT ?, ?, ?, p.id, ?, ?, ?, p.currency, ?, ?, ?, NULL, NULL, ?, 'pending', 'email'
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE p.id = ? AND c.workspace_id = ?
      AND p.is_archived = 0 AND c.is_archived = 0
      AND NOT EXISTS (
          SELECT 1 FROM processed_emails pe
          WHERE pe.workspace_id = ? AND pe.message_id = ?
            AND pe.status IN ('parsed', 'ignored')
      )
    """
    return sql, [
        tx_id,
        workspace_id,
        user_id,
        category_id,
        kind,
        amount_minor,
        original_amount_minor,
        original_currency,
        tx_date,
        note,
        pocket_id,
        workspace_id,
        workspace_id,
        message_id,
    ]


def upsert_processed_email_for_tx(
    workspace_id: str,
    message_id: str,
    sender: str,
    subject: str,
    reason: str,
    tx_id: str,
    extracted_json: str,
) -> tuple[str, list]:
    sql = """
    INSERT INTO processed_emails (
        workspace_id, message_id, sender, subject, status, reason, tx_id, extracted_json
    )
    SELECT ?, ?, ?, ?, 'parsed', ?, t.id, ?
    FROM transactions t
    WHERE t.id = ? AND t.workspace_id = ?
    ON CONFLICT(workspace_id, message_id) DO UPDATE SET
        sender = excluded.sender,
        subject = excluded.subject,
        processed_at = CURRENT_TIMESTAMP,
        status = 'parsed',
        reason = excluded.reason,
        tx_id = excluded.tx_id,
        extracted_json = excluded.extracted_json
    WHERE processed_emails.status = 'failed'
    """
    return sql, [
        workspace_id,
        message_id,
        sender,
        subject,
        reason,
        extracted_json,
        tx_id,
        workspace_id,
    ]


def select_recent_processed_emails(workspace_id: str, limit: int = 15) -> tuple[str, list]:
    sql = """
    SELECT message_id, sender, subject, processed_at, status, reason, tx_id
    FROM processed_emails
    WHERE workspace_id = ?
    ORDER BY processed_at DESC, rowid DESC
    LIMIT ?
    """
    return sql, [workspace_id, limit]


def select_duplicate_candidates(
    workspace_id: str,
    date_from: str,
    date_to: str,
) -> tuple[str, list]:
    sql = """
    SELECT id, kind, amount_minor, currency, original_amount_minor,
           original_currency, tx_date, note, source, status
    FROM transactions
    WHERE workspace_id = ?
      AND tx_date >= ? AND tx_date <= ?
      AND kind IN ('expense', 'income')
    ORDER BY tx_date DESC, created_at DESC
    """
    return sql, [workspace_id, date_from, date_to]
