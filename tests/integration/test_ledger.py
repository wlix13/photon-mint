import sqlite3
from datetime import date
from pathlib import Path

import pytest
from domain.errors import InsufficientBalance, NotFound
from domain.models import DomainValidationError
from infra.sqlite_repo import SqliteRepository

MIGRATION = Path(__file__).parent.parent.parent / "migrations" / "0001_init.sql"
TODAY = date.today().isoformat()


@pytest.fixture
def conn():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(MIGRATION.read_text())
    return conn


@pytest.fixture
def repo(conn):
    return SqliteRepository(conn)


@pytest.fixture
async def world(repo):
    user, ws = await repo.provision_user("tester@local.test")
    card = await repo.create_card(
        ws.id,
        "Freedom KZ",
        "",
        "#38bdf8",
        True,
        [("KZT", 100_00)],
    )
    return (
        user,
        ws,
        card.pockets[0],
    )


def balance_of(repo: SqliteRepository, pocket_id: str) -> int:
    row = repo.conn.execute(
        "SELECT opening_balance_minor + COALESCE(("
        "SELECT SUM(CASE kind WHEN 'income' THEN amount_minor WHEN 'transfer_in' THEN amount_minor"
        " WHEN 'expense' THEN -amount_minor WHEN 'transfer_out' THEN -amount_minor"
        " WHEN 'adjustment' THEN amount_minor END)"
        " FROM transactions WHERE pocket_id = ? AND status = 'confirmed'), 0) AS balance"
        " FROM pockets WHERE id = ?",
        [pocket_id, pocket_id],
    ).fetchone()
    return row["balance"]


async def make_transfer_pair(
    repo,
    ws,
    user_id,
    source,
    dest,
    out_minor,
    in_minor,
    note="convert",
):
    source_card = await repo.create_card(
        ws.id,
        "Card A",
        "",
        "#38bdf8",
        True,
        [(source, 100_00)],
    )
    dest_card = await repo.create_card(
        ws.id,
        "Card B",
        "",
        "#a78bfa",
        True,
        [(dest, 0)],
    )
    pair = await repo.create_transfer(
        ws.id,
        user_id,
        source_card.pockets[0].id,
        dest_card.pockets[0].id,
        out_minor,
        in_minor,
        TODAY,
        note,
    )
    return (
        source_card.pockets[0],
        dest_card.pockets[0],
        pair,
    )


async def test_expense_and_income_update_derived_balance(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    await repo.create_expense(
        ws.id,
        user.id,
        pocket.id,
        30_00,
        None,
        None,
        TODAY,
        "coffee",
        None,
    )
    await repo.create_income(
        ws.id,
        user.id,
        pocket.id,
        50_00,
        TODAY,
        "refund",
        None,
    )
    assert balance_of(repo, pocket.id) == 120_00


async def test_expense_exceeding_balance_rejects_and_writes_nothing(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    with pytest.raises(InsufficientBalance) as e:
        await repo.create_expense(
            ws.id,
            user.id,
            pocket.id,
            150_00,
            None,
            None,
            TODAY,
            "big",
            None,
        )
    assert "Not enough balance in Freedom KZ (KZT)" in str(e.value)
    count = repo.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert count == 0
    assert balance_of(repo, pocket.id) == 100_00


async def test_cross_currency_expense_preserves_original(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    tx = await repo.create_expense(
        ws.id, user.id, pocket.id, 29_50, 5_49, "EUR", TODAY, "vps", None
    )
    assert tx.currency == "KZT"
    assert tx.amount_minor == 29_50
    assert tx.original_amount_minor == 5_49
    assert tx.original_currency == "EUR"


async def test_transfer_moves_both_legs_atomically(repo, world):
    (
        user,
        ws,
        _,
    ) = world
    (
        source,
        dest,
        pair,
    ) = await make_transfer_pair(
        repo,
        ws,
        user.id,
        "RUB",
        "KZT",
        40_00,
        260_00,
    )
    assert {tx.kind for tx in pair} == {"transfer_out", "transfer_in"}
    assert pair[0].transfer_group_id == pair[1].transfer_group_id
    assert balance_of(repo, source.id) == 60_00
    assert balance_of(repo, dest.id) == 260_00

    month_start = date.today().replace(day=1).isoformat()
    rows = await repo.month_rows(ws.id, month_start, TODAY)
    assert rows == []


async def test_transfer_rejects_insufficient_source(repo, world):
    (
        user,
        ws,
        _,
    ) = world
    source_card = await repo.create_card(
        ws.id,
        "Card A",
        "",
        "#38bdf8",
        True,
        [("RUB", 10_00)],
    )
    dest_card = await repo.create_card(
        ws.id,
        "Card B",
        "",
        "#a78bfa",
        True,
        [("KZT", 0)],
    )
    with pytest.raises(InsufficientBalance):
        await repo.create_transfer(
            ws.id,
            user.id,
            source_card.pockets[0].id,
            dest_card.pockets[0].id,
            20_00,
            130_00,
            TODAY,
            "too much",
        )


async def test_delete_transfer_reverses_both_legs(repo, world):
    (
        user,
        ws,
        _,
    ) = world
    (
        source,
        dest,
        pair,
    ) = await make_transfer_pair(
        repo,
        ws,
        user.id,
        "RUB",
        "KZT",
        40_00,
        260_00,
    )
    await repo.delete_transfer_pair(pair[0].transfer_group_id, ws.id)
    assert balance_of(repo, source.id) == 100_00
    assert balance_of(repo, dest.id) == 0


async def test_delete_transfer_rejects_when_dest_spent(repo, world):
    (
        user,
        ws,
        _,
    ) = world
    (
        source,
        dest,
        pair,
    ) = await make_transfer_pair(
        repo,
        ws,
        user.id,
        "RUB",
        "KZT",
        40_00,
        260_00,
    )
    await repo.create_expense(
        ws.id,
        user.id,
        dest.id,
        200_00,
        None,
        None,
        TODAY,
        "spent",
        None,
    )
    with pytest.raises(InsufficientBalance):
        await repo.delete_transfer_pair(pair[0].transfer_group_id, ws.id)
    assert balance_of(repo, source.id) == 60_00
    assert balance_of(repo, dest.id) == 60_00


async def test_reconcile_inserts_signed_delta(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    adjustment = await repo.reconcile_pocket(
        pocket.id,
        ws.id,
        user.id,
        90_00,
        TODAY,
        "",
    )
    assert adjustment is not None
    assert adjustment.amount_minor == -10_00
    assert balance_of(repo, pocket.id) == 90_00


async def test_reconcile_noop_when_target_matches(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    result = await repo.reconcile_pocket(
        pocket.id,
        ws.id,
        user.id,
        100_00,
        TODAY,
        "",
    )
    assert result is None
    count = repo.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert count == 0


async def test_edit_expense_beyond_balance_rejects(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    tx = await repo.create_expense(
        ws.id, user.id, pocket.id, 30_00, None, None, TODAY, "coffee", None
    )
    with pytest.raises(InsufficientBalance):
        await repo.edit_transaction(
            tx.id,
            ws.id,
            150_00,
            pocket.id,
            TODAY,
            None,
            "coffee",
        )
    assert balance_of(repo, pocket.id) == 70_00


async def test_edit_expense_updates_balance(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    tx = await repo.create_expense(
        ws.id, user.id, pocket.id, 30_00, None, None, TODAY, "coffee", None
    )
    await repo.edit_transaction(
        tx.id,
        ws.id,
        25_00,
        pocket.id,
        TODAY,
        None,
        "coffee",
    )
    assert balance_of(repo, pocket.id) == 75_00


async def test_delete_income_rejects_when_balance_would_go_negative(repo, world):
    (
        user,
        ws,
        pocket,
    ) = world
    income = await repo.create_income(
        ws.id,
        user.id,
        pocket.id,
        150_00,
        TODAY,
        "gift",
        None,
    )
    await repo.create_expense(
        ws.id,
        user.id,
        pocket.id,
        200_00,
        None,
        None,
        TODAY,
        "laptop",
        None,
    )
    with pytest.raises(InsufficientBalance):
        await repo.delete_transaction(income.id, ws.id)
    assert balance_of(repo, pocket.id) == 50_00


async def test_edit_transfer_pair_updates_both_legs(repo, world):
    (
        user,
        ws,
        _,
    ) = world
    (
        source,
        dest,
        pair,
    ) = await make_transfer_pair(
        repo,
        ws,
        user.id,
        "RUB",
        "KZT",
        40_00,
        260_00,
    )
    await repo.edit_transfer_pair(
        pair[0].transfer_group_id,
        ws.id,
        30_00,
        195_00,
        TODAY,
        "edited",
    )
    assert balance_of(repo, source.id) == 70_00
    assert balance_of(repo, dest.id) == 195_00


async def test_edit_transfer_pair_rejects_insufficient(repo, world):
    (
        user,
        ws,
        _,
    ) = world
    (
        source,
        dest,
        pair,
    ) = await make_transfer_pair(
        repo,
        ws,
        user.id,
        "RUB",
        "KZT",
        40_00,
        260_00,
    )
    with pytest.raises(InsufficientBalance):
        await repo.edit_transfer_pair(
            pair[0].transfer_group_id, ws.id, 150_00, 975_00, TODAY, "too much"
        )
    assert balance_of(repo, source.id) == 60_00
    assert balance_of(repo, dest.id) == 260_00


async def test_delete_missing_transaction_raises_not_found(repo, world):
    (
        _user,
        ws,
        _pocket,
    ) = world
    with pytest.raises(NotFound):
        await repo.delete_transaction("missing-id", ws.id)


async def test_transfer_to_archived_dest_inserts_zero_rows(repo, world):
    user, ws, source = world
    dest_card = await repo.create_card(ws.id, "Dest", "", "#a78bfa", True, [("KZT", 0)])
    dest = dest_card.pockets[0]
    await repo.archive_pocket(dest.id, ws.id, True)
    with pytest.raises(InsufficientBalance):
        await repo.create_transfer(ws.id, user.id, source.id, dest.id, 20_00, 100_00, TODAY, "x")
    assert balance_of(repo, source.id) == 100_00
    assert repo.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


async def test_edit_transaction_updates_currency_on_pocket_switch(repo, world):
    user, ws, source = world
    dest_card = await repo.create_card(ws.id, "KZT Card", "", "#a78bfa", True, [("KZT", 500_00)])
    dest = dest_card.pockets[0]
    tx = await repo.create_expense(ws.id, user.id, source.id, 10_00, None, None, TODAY, "tea", None)
    await repo.edit_transaction(tx.id, ws.id, 200_00, dest.id, TODAY, None, "tea")
    updated = await repo.get_transaction(tx.id, ws.id)
    assert updated is not None
    assert (updated.pocket_id, updated.currency, updated.amount_minor) == (dest.id, "KZT", 200_00)
    assert balance_of(repo, source.id) == 100_00
    assert balance_of(repo, dest.id) == 300_00


async def test_provision_user_is_idempotent_on_duplicate_email(repo: SqliteRepository):
    first_user, first_ws = await repo.provision_user("dup@example.com")
    second_user, second_ws = await repo.provision_user("dup@example.com")
    assert second_user.id == first_user.id
    assert second_ws.id == first_ws.id
    count = repo.conn.execute(
        "SELECT COUNT(*) FROM users WHERE email = ?",
        ("dup@example.com",),
    ).fetchone()[0]
    assert count == 1


async def test_edit_transaction_rejects_transfer_leg(repo, world):
    user, ws, source = world
    dest_card = await repo.create_card(ws.id, "KZT Card", "", "#a78bfa", True, [("KZT", 0)])
    dest = dest_card.pockets[0]
    legs = await repo.create_transfer(
        ws.id, user.id, source.id, dest.id, 10_00, 500_00, TODAY, "fx"
    )
    with pytest.raises(DomainValidationError):
        await repo.edit_transaction(legs[0].id, ws.id, 5_00, source.id, TODAY, None, "bad edit")
    updated = await repo.get_transaction(legs[0].id, ws.id)
    assert updated is not None
    assert updated.amount_minor == 10_00


pytestmark = pytest.mark.integration
