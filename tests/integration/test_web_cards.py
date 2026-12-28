import sqlite3

import pytest
from fastapi import FastAPI
from httpx import AsyncClient


async def test_create_card_with_pockets_via_post(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    conn: sqlite3.Connection = app.state.repo.conn
    pockets = conn.execute(
        "SELECT p.currency, p.opening_balance_minor FROM pockets p ORDER BY p.currency"
    ).fetchall()
    assert [(p["currency"], p["opening_balance_minor"]) for p in pockets] == [
        ("KZT", 2500_50),
        ("USD", 100_00),
    ]
    income_rows = conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE kind = 'income'"
    ).fetchone()[0]
    assert income_rows == 0


async def test_archive_and_restore_pocket(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["KZT"]
    conn: sqlite3.Connection = app.state.repo.conn
    response = await client.patch(
        f"/pockets/{pocket}",
        data={"archive": "1"},
    )
    assert response.status_code == 200
    archived = conn.execute(
        "SELECT is_archived FROM pockets WHERE id = ?",
        (pocket,),
    ).fetchone()[0]
    assert archived == 1
    response = await client.patch(
        f"/pockets/{pocket}",
        data={"archive": "0"},
    )
    assert response.status_code == 200
    restored = conn.execute(
        "SELECT is_archived FROM pockets WHERE id = ?",
        (pocket,),
    ).fetchone()[0]
    assert restored == 0


async def test_duplicate_pocket_currency_returns_422(client: AsyncClient, provision_card: dict):
    response = await client.post(
        f"/cards/{provision_card['card_id']}/pockets",
        data={"currency": "USD", "initial_balance": "1"},
    )
    assert response.status_code == 422
    assert "already exists" in response.text


async def test_reconcile_sets_real_balance(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    pocket = provision_card["pockets"]["USD"]
    response = await client.post(
        f"/pockets/{pocket}/reconcile",
        data={
            "target_balance": "80.25",
            "note": "bank statement",
            "tx_date": "2026-12-12",
        },
    )
    assert response.status_code == 200
    assert balance(pocket) == 80_25
    conn: sqlite3.Connection = app.state.repo.conn
    row = conn.execute(
        "SELECT kind, amount_minor, note FROM transactions WHERE kind = 'adjustment'"
    ).fetchone()
    assert (row["amount_minor"], row["note"]) == (-19_75, "bank statement")


async def test_update_card_and_archive_restore(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    card_id = provision_card["card_id"]
    conn: sqlite3.Connection = app.state.repo.conn
    upd = await client.patch(
        f"/cards/{card_id}",
        data={
            "name": "Freedom Updated",
            "institution": "Freedom",
            "color_hex": "#2dd4bf",
            "include_in_total": "on",
            "sort_order": "1",
        },
    )
    assert upd.status_code == 200
    row = conn.execute("SELECT name, institution FROM cards WHERE id = ?", (card_id,)).fetchone()
    assert (row["name"], row["institution"]) == ("Freedom Updated", "Freedom")

    arch = await client.post(f"/cards/{card_id}/archive", data={"archive": "1"})
    assert arch.status_code == 200
    assert conn.execute("SELECT is_archived FROM cards WHERE id = ?", (card_id,)).fetchone()[0] == 1

    rest = await client.post(f"/cards/{card_id}/archive", data={"archive": "0"})
    assert rest.status_code == 200
    assert conn.execute("SELECT is_archived FROM cards WHERE id = ?", (card_id,)).fetchone()[0] == 0


async def test_archive_card_and_pocket_blocked_by_active_recurring(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    card_id = provision_card["card_id"]
    usd = provision_card["pockets"]["USD"]
    await client.post(
        "/recurring",
        data={
            "name": "Sub",
            "pocket_id": usd,
            "billing_amount": "10",
            "billing_currency": "USD",
            "interval_count": "1",
            "interval_unit": "month",
            "next_due_date": "2026-12-20",
        },
    )
    r_card = await client.post(f"/cards/{card_id}/archive", data={"archive": "1"})
    assert r_card.status_code == 422
    r_pocket = await client.patch(f"/pockets/{usd}", data={"archive": "1"})
    assert r_pocket.status_code == 422


async def test_restore_pocket_blocked_by_duplicate_currency(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    card_id = provision_card["card_id"]
    kzt = provision_card["pockets"]["KZT"]
    await client.patch(f"/pockets/{kzt}", data={"archive": "1"})
    add = await client.post(
        f"/cards/{card_id}/pockets",
        data={"currency": "KZT", "initial_balance": "0"},
    )
    assert add.status_code == 200
    restore = await client.patch(f"/pockets/{kzt}", data={"archive": "0"})
    assert restore.status_code == 422
    assert "already exists" in restore.text


pytestmark = pytest.mark.integration
