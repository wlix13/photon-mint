import sqlite3
from datetime import date

import pytest
from domain.recurring import advance_due_date
from infra.cron import process_recurring_due
from infra.sqlite_repo import SqliteRepository

from .db_helpers import apply_migrations

pytestmark = pytest.mark.integration


async def _world(repo: SqliteRepository):
    user, ws = await repo.provision_user("dev@local.test")
    card = await repo.create_card(
        ws.id,
        "Card",
        "",
        "#38bdf8",
        True,
        [("USD", 100_00), ("KZT", 0)],
    )
    return (
        user,
        ws,
        card,
    )


def _due_date(conn):
    row = conn.execute("SELECT next_due_date FROM recurring_items").fetchone()
    return row["next_due_date"]


@pytest.fixture
def cron_repo():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    apply_migrations(conn)
    return SqliteRepository(conn)


async def test_cron_auto_confirms_due_item(cron_repo: SqliteRepository):
    (
        user,
        ws,
        card,
    ) = await _world(cron_repo)
    pocket = card.pockets[0]
    item_id = await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Netflix",
        10_00,
        "USD",
        "month",
        1,
        date.today().isoformat(),
        True,
        "{}",
        [],
    )
    stats = await process_recurring_due(
        cron_repo,
        fetch_text=None,
    )
    assert stats["auto_confirmed"] == 1
    conn = cron_repo.conn
    tx = conn.execute(
        "SELECT * FROM transactions WHERE recurring_id = ?",
        (item_id,),
    ).fetchone()
    assert (
        tx["kind"],
        tx["status"],
        tx["source"],
        tx["amount_minor"],
    ) == (
        "expense",
        "confirmed",
        "recurring",
        10_00,
    )
    balance = conn.execute(
        "SELECT opening_balance_minor + COALESCE((SELECT SUM(-amount_minor) FROM transactions"
        " WHERE pocket_id = ? AND status = 'confirmed'), 0) FROM pockets WHERE id = ?",
        (pocket.id, pocket.id),
    ).fetchone()[0]
    assert balance == 90_00
    expected_due = advance_due_date(date.today(), "month", 1).isoformat()
    assert _due_date(conn) == expected_due


async def test_cron_auto_confirm_degrades_on_insufficient_balance(cron_repo: SqliteRepository):
    (
        user,
        ws,
        card,
    ) = await _world(cron_repo)
    pocket = card.pockets[1]  # KZT, zero balance
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Big Bill",
        50_00,
        "KZT",
        "month",
        1,
        date.today().isoformat(),
        True,
        "{}",
        [],
    )
    stats = await process_recurring_due(
        cron_repo,
        fetch_text=None,
    )
    assert stats["degraded"] == 1
    conn = cron_repo.conn
    tx = conn.execute("SELECT status, note FROM transactions WHERE kind = 'expense'").fetchone()
    assert tx["status"] == "pending"
    assert "insufficient balance for auto-confirm" in tx["note"]


async def test_cron_prompt_creates_pending_same_currency(cron_repo: SqliteRepository):
    (
        user,
        ws,
        card,
    ) = await _world(cron_repo)
    pocket = card.pockets[0]
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Variable Net",
        0,
        "USD",
        "month",
        1,
        date.today().isoformat(),
        False,
        "{}",
        [],
    )
    stats = await process_recurring_due(
        cron_repo,
        fetch_text=None,
    )
    assert stats["pending_created"] == 1
    conn = cron_repo.conn
    tx = conn.execute("SELECT status, amount_minor, note FROM transactions").fetchone()
    assert (
        tx["status"],
        tx["amount_minor"],
        tx["note"],
    ) == (
        "pending",
        0,
        "Variable Net",
    )


async def test_cron_prompt_cross_currency_prefills_from_fx(cron_repo: SqliteRepository):
    (
        user,
        ws,
        card,
    ) = await _world(cron_repo)
    pocket = card.pockets[1]  # KZT
    await cron_repo.upsert_fx_rates(
        [
            (
                date.today().isoformat(),
                "USD",
                1.0,
                "nbk",
            ),
            (
                date.today().isoformat(),
                "KZT",
                500.0,
                "nbk",
            ),
        ]
    )
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Hetzner",
        5_00,
        "USD",
        "month",
        1,
        date.today().isoformat(),
        False,
        "{}",
        [],
    )
    stats = await process_recurring_due(
        cron_repo,
        fetch_text=None,
    )
    assert stats["pending_created"] == 1
    conn = cron_repo.conn
    tx = conn.execute(
        "SELECT amount_minor, original_amount_minor, original_currency FROM transactions"
    ).fetchone()
    assert tx["amount_minor"] == 250_000  # 5.00 USD at 500 KZT/USD
    assert (tx["original_amount_minor"], tx["original_currency"]) == (5_00, "USD")


async def test_cron_replay_is_idempotent(cron_repo: SqliteRepository):
    (
        user,
        ws,
        card,
    ) = await _world(cron_repo)
    pocket = card.pockets[0]
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Netflix",
        10_00,
        "USD",
        "month",
        1,
        date.today().isoformat(),
        True,
        "{}",
        [],
    )
    await process_recurring_due(
        cron_repo,
        fetch_text=None,
    )
    # Force due date back to simulate replayed cron
    cron_repo.conn.execute(
        "UPDATE recurring_items SET next_due_date = ?", (date.today().isoformat(),)
    )
    stats = await process_recurring_due(
        cron_repo,
        fetch_text=None,
    )
    assert stats["replayed"] == 1
    conn = cron_repo.conn
    count = conn.execute("SELECT COUNT(*) FROM transactions WHERE source = 'recurring'").fetchone()[
        0
    ]
    assert count == 1


async def test_cron_skips_archived_pocket(cron_repo: SqliteRepository):
    (
        user,
        ws,
        card,
    ) = await _world(cron_repo)
    pocket = card.pockets[0]
    await cron_repo.archive_pocket(pocket.id, ws.id, True)
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Netflix",
        10_00,
        "USD",
        "month",
        1,
        date.today().isoformat(),
        True,
        "{}",
        [],
    )
    stats = await process_recurring_due(
        cron_repo,
        fetch_text=None,
    )
    assert stats["items"] == 0
    assert stats["auto_confirmed"] == 0
    assert cron_repo.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


async def test_cron_invalid_timezone_skips_bad_workspace(cron_repo: SqliteRepository):
    user1, ws1 = await cron_repo.provision_user("bad@local.test")
    await cron_repo.update_user_preferences(user1.id, "USD", "Mars/Olympus")
    user2, ws2 = await cron_repo.provision_user("good@local.test")
    card2 = await cron_repo.create_card(ws2.id, "Card", "", "#38bdf8", True, [("USD", 50_00)])
    await cron_repo.create_recurring_item(
        ws2.id,
        card2.pockets[0].id,
        None,
        "Bill",
        10_00,
        "USD",
        "month",
        1,
        date.today().isoformat(),
        True,
        "{}",
        [],
    )
    stats = await process_recurring_due(cron_repo, fetch_text=None)
    assert stats["auto_confirmed"] == 1


async def test_prompt_occurrence_does_not_advance_when_insert_returns_zero():
    from infra.cron import _prompt_occurrence

    class ZeroInsertRepo:
        def new_id(self):
            return "tx-1"

        async def run_batch(self, statements):
            assert "EXISTS" in statements[1][0]
            return [0, 0]

    stats = {"pending_created": 0}
    row = {
        "id": "r-1",
        "workspace_id": "w-1",
        "category_id": None,
        "billing_amount_minor": 1000,
        "billing_currency": "USD",
        "pocket_currency": "USD",
        "name": "Bill",
    }
    await _prompt_occurrence(
        ZeroInsertRepo(),
        None,
        row,
        date(2026, 12, 1),
        date(2027, 1, 1),
        stats,
    )
    assert stats["pending_created"] == 0


async def test_cron_sends_consolidated_pending_and_upcoming_reminders(cron_repo: SqliteRepository):
    from datetime import timedelta

    from infra.notifier import NotificationEvent

    class RecordingNotifier:
        def __init__(self):
            self.events: list[tuple[str, NotificationEvent]] = []

        async def notify(self, workspace_id: str, event: NotificationEvent) -> bool:
            self.events.append((workspace_id, event))
            return True

    _user, ws, card = await _world(cron_repo)
    pocket = card.pockets[0]
    today = date.today()
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Bill A",
        10_00,
        "USD",
        "month",
        1,
        today.isoformat(),
        False,
        "{}",
        [],
    )
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Bill B",
        15_00,
        "USD",
        "month",
        1,
        today.isoformat(),
        False,
        "{}",
        [],
    )
    soon = (today + timedelta(days=2)).isoformat()
    await cron_repo.create_recurring_item(
        ws.id,
        pocket.id,
        None,
        "Domain Renewal",
        12_00,
        "USD",
        "year",
        1,
        soon,
        False,
        "{}",
        [],
        notify_days_before=3,
    )
    notifier = RecordingNotifier()
    stats = await process_recurring_due(cron_repo, fetch_text=None, notifier=notifier)
    assert stats["pending_created"] == 2
    assert stats["pending_notified"] == 1
    assert stats["notified"] == 1
    kinds = [e.kind for _, e in notifier.events]
    assert kinds == ["recurring_pending", "recurring_upcoming"]

    notifier2 = RecordingNotifier()
    stats2 = await process_recurring_due(cron_repo, fetch_text=None, notifier=notifier2)
    assert stats2["notified"] == 0
    assert notifier2.events == []
