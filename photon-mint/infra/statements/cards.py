from .shared import effects_sum

INSERT_CARD = """
    INSERT INTO cards (
        id, workspace_id, name, institution, color_hex, include_in_total, match_hints
    )
    VALUES (?, ?, ?, ?, ?, ?, ?)
"""

INSERT_POCKET = """
    INSERT INTO pockets (id, card_id, currency, opening_balance_minor)
    VALUES (?, ?, ?, ?)
"""

UPDATE_CARD = """
    UPDATE cards
    SET name = ?, institution = ?, color_hex = ?, include_in_total = ?,
        sort_order = ?, is_archived = ?, match_hints = ?
    WHERE id = ? AND workspace_id = ?
"""

SELECT_CARD = """
    SELECT id, name, institution, color_hex, include_in_total, sort_order, is_archived, match_hints
    FROM cards
    WHERE id = ? AND workspace_id = ?
"""


def insert_card(
    card_id: str,
    workspace_id: str,
    name: str,
    institution: str,
    color_hex: str,
    include_in_total: bool,
    match_hints: str = "",
) -> tuple[str, list]:
    return INSERT_CARD, [
        card_id,
        workspace_id,
        name,
        institution,
        color_hex,
        int(include_in_total),
        match_hints,
    ]


def select_card(card_id: str, workspace_id: str) -> tuple[str, list]:
    return SELECT_CARD, [card_id, workspace_id]


def update_card(
    card_id: str,
    workspace_id: str,
    name: str,
    institution: str,
    color_hex: str,
    include_in_total: bool,
    sort_order: int,
    is_archived: bool,
    match_hints: str = "",
) -> tuple[str, list]:
    return UPDATE_CARD, [
        name,
        institution,
        color_hex,
        int(include_in_total),
        sort_order,
        int(is_archived),
        match_hints,
        card_id,
        workspace_id,
    ]


POCKET_BASE = f"""
    SELECT p.id, p.card_id, p.currency, p.opening_balance_minor, p.is_archived,
           c.name AS card_name, c.institution AS card_institution,
           c.color_hex, c.include_in_total, c.sort_order,
           c.is_archived AS card_is_archived, c.workspace_id, c.match_hints,
           p.opening_balance_minor + {effects_sum("p.id")} AS balance_minor
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
"""

CARD_BASE = f"""
    SELECT p.id, c.id AS card_id, p.currency, p.opening_balance_minor, p.is_archived,
           c.name AS card_name, c.institution AS card_institution,
           c.color_hex, c.include_in_total, c.sort_order,
           c.is_archived AS card_is_archived, c.workspace_id, c.match_hints,
           p.opening_balance_minor + {effects_sum("p.id")} AS balance_minor
    FROM cards c
    LEFT JOIN pockets p ON p.card_id = c.id
"""


def select_pocket(pocket_id: str, workspace_id: str) -> tuple[str, list]:
    return POCKET_BASE + "    WHERE p.id = ? AND c.workspace_id = ?", [pocket_id, workspace_id]


def select_cards_with_pockets(workspace_id: str) -> tuple[str, list]:
    sql = (
        CARD_BASE
        + """
    WHERE c.workspace_id = ? AND c.is_archived = 0
    ORDER BY c.sort_order, c.name, p.created_at, p.id
    """
    )
    return sql, [workspace_id]


def select_archived_cards(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT p.id, c.id AS card_id, p.currency, p.opening_balance_minor, p.is_archived,
           c.name AS card_name, c.institution AS card_institution,
           c.color_hex, c.include_in_total, c.sort_order,
           c.is_archived AS card_is_archived, c.workspace_id, c.match_hints,
           p.opening_balance_minor AS balance_minor
    FROM cards c
    LEFT JOIN pockets p ON p.card_id = c.id
    WHERE c.workspace_id = ? AND c.is_archived = 1
    ORDER BY c.sort_order, c.name, p.created_at, p.id
    """
    return sql, [workspace_id]


def select_pocket_currencies(workspace_id: str) -> tuple[str, list]:
    sql = """
    SELECT DISTINCT p.currency
    FROM pockets p
    JOIN cards c ON c.id = p.card_id
    WHERE c.workspace_id = ? AND c.is_archived = 0 AND p.is_archived = 0
    ORDER BY p.currency
    """
    return sql, [workspace_id]


def select_active_recurring_names_on_card(
    card_id: str,
    workspace_id: str,
) -> tuple[str, list]:
    sql = (
        "SELECT r.name FROM recurring_items r"
        " JOIN pockets p ON p.id = r.pocket_id"
        " WHERE p.card_id = ? AND r.workspace_id = ? AND r.is_active = 1"
    )
    return sql, [card_id, workspace_id]


def update_card_archive(
    card_id: str,
    workspace_id: str,
    archive: bool,
) -> tuple[str, list]:
    sql = """
    UPDATE cards
    SET is_archived = ?
    WHERE id = ? AND workspace_id = ?
    AND (
        ? = 0
        OR NOT EXISTS (
            SELECT 1 FROM recurring_items r
            JOIN pockets p ON p.id = r.pocket_id
            WHERE p.card_id = cards.id AND r.is_active = 1
        )
    )
    """
    return sql, [
        int(archive),
        card_id,
        workspace_id,
        int(archive),
    ]


def update_pocket_archive(
    archive: bool,
    pocket_id: str,
    workspace_id: str,
) -> tuple[str, list]:
    sql = """
    UPDATE pockets
    SET is_archived = ?
    WHERE id = ? AND card_id IN (SELECT c.id FROM cards c WHERE c.workspace_id = ?)
    AND (
        ? = 0
        OR NOT EXISTS (
            SELECT 1 FROM recurring_items r
            WHERE r.pocket_id = pockets.id AND r.is_active = 1
        )
    )
    """
    return sql, [
        int(archive),
        pocket_id,
        workspace_id,
        int(archive),
    ]


def select_active_recurring_names_on_pocket(
    pocket_id: str,
    workspace_id: str,
) -> tuple[str, list]:
    sql = (
        "SELECT name FROM recurring_items"
        " WHERE pocket_id = ? AND workspace_id = ? AND is_active = 1"
    )
    return sql, [pocket_id, workspace_id]


def insert_pocket(
    pocket_id: str,
    card_id: str,
    currency: str,
    opening_minor: int,
):
    return INSERT_POCKET, [
        pocket_id,
        card_id,
        currency,
        opening_minor,
    ]
