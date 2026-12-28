EFFECT = """CASE t.kind
    WHEN 'income' THEN t.amount_minor
    WHEN 'transfer_in' THEN t.amount_minor
    WHEN 'expense' THEN -t.amount_minor
    WHEN 'transfer_out' THEN -t.amount_minor
    WHEN 'adjustment' THEN t.amount_minor
END"""


def effects_sum(pocket_ref: str, exclusion: str = "") -> str:
    # Sum of confirmed transaction effects on one pocket
    # Exclusion is raw SQL appended to inner WHERE (params belong to caller)
    return (
        "COALESCE((SELECT SUM(_EFFECT_) FROM transactions t "
        f"WHERE t.pocket_id = {pocket_ref} AND t.status = 'confirmed'{exclusion}), 0)"
    ).replace(
        "_EFFECT_",
        EFFECT,
    )


TX_COLUMNS = """id, workspace_id, created_by_user_id, pocket_id, category_id, kind,
    amount_minor, currency, original_amount_minor, original_currency, tx_date,
    transfer_group_id, recurring_id, note, status, source"""


KIND_SIGN = {
    "income": "+",
    "transfer_in": "+",
    "adjustment": "+",
    "expense": "-",
    "transfer_out": "-",
}
