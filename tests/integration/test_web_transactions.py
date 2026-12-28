import sqlite3
from datetime import date

import pytest
from fastapi import FastAPI
from httpx import AsyncClient


async def test_quick_add_expense_updates_fragments(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    pocket = provision_card["pockets"]["USD"]
    response = await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "12.50",
            "note": "coffee",
            "tx_date": "2026-12-12",
        },
    )
    assert response.status_code == 200
    assert response.text.count('hx-swap-oob="true"') == 3
    assert 'id="hero"' in response.text
    assert "Expense saved" in response.headers["hx-trigger"]
    assert "closeModal" in response.headers["hx-trigger"]
    assert balance(pocket) == 87_50
    conn: sqlite3.Connection = app.state.repo.conn
    row = conn.execute("SELECT kind, amount_minor, status, source FROM transactions").fetchone()
    assert (
        row["kind"],
        row["amount_minor"],
        row["status"],
        row["source"],
    ) == (
        "expense",
        12_50,
        "confirmed",
        "web",
    )


async def test_expense_beyond_balance_returns_422_partial(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    pocket = provision_card["pockets"]["USD"]
    response = await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "500",
            "tx_date": "2026-12-12",
        },
    )
    assert response.status_code == 422
    assert 'class="form-error"' in response.text
    assert "Not enough balance" in response.text
    conn: sqlite3.Connection = app.state.repo.conn
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
    assert balance(pocket) == 100_00


async def test_transfer_moves_both_pockets(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    source = provision_card["pockets"]["USD"]
    dest = provision_card["pockets"]["KZT"]
    response = await client.post(
        "/transactions/transfer",
        data={
            "source_pocket_id": source,
            "dest_pocket_id": dest,
            "out_amount": "40",
            "in_amount": "20 000",
            "tx_date": "2026-12-12",
            "note": "convert",
        },
    )
    assert response.status_code == 200
    assert balance(source) == 60_00
    assert balance(dest) == 2_250_050
    conn: sqlite3.Connection = app.state.repo.conn
    legs = conn.execute(
        "SELECT kind, amount_minor, transfer_group_id FROM transactions ORDER BY kind"
    ).fetchall()
    assert [leg["kind"] for leg in legs] == ["transfer_in", "transfer_out"]
    assert legs[0]["transfer_group_id"] == legs[1]["transfer_group_id"]


async def test_transactions_page_lists_and_filters(client: AsyncClient, provision_card: dict):
    pocket = provision_card["pockets"]["USD"]
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "5",
            "tx_date": "2026-12-12",
        },
    )
    await client.post(
        "/transactions",
        data={
            "kind": "income",
            "pocket_id": pocket,
            "amount": "7",
            "tx_date": "2026-12-12",
        },
    )
    response = await client.get(
        "/transactions",
        params={"month": "2026-12"},
    )
    assert response.status_code == 200
    assert "2026-12-12" in response.text
    assert "Spent this month" in response.text

    response = await client.get(
        "/transactions",
        params={"month": "2026-12", "kind": "received"},
    )
    assert response.status_code == 200
    assert "Received" in response.text

    response = await client.get(
        "/transactions",
        params={"month": "2026-11"},
    )
    assert response.status_code == 200
    assert "No transactions in this view" in response.text


async def test_delete_transaction_removes_row(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    pocket = provision_card["pockets"]["USD"]
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "5",
            "tx_date": "2026-12-12",
        },
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tx_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    response = await client.request(
        "DELETE",
        f"/transactions/{tx_id}",
        data={"month": "2026-12"},
    )
    assert response.status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
    assert balance(pocket) == 100_00


async def test_tx_rows_hx_vals_survive_hostile_query(
    client: AsyncClient,
    provision_card: dict,
):
    import json
    import re

    pocket = provision_card["pockets"]["USD"]
    hostile_q = '"},{"evil":"1'
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "5",
            "note": hostile_q,
            "tx_date": "2026-12-12",
        },
    )
    response = await client.get(
        "/transactions",
        params={"month": "2026-12", "q": hostile_q},
    )
    assert response.status_code == 200
    hx_vals = re.findall(r"hx-vals='([^']*)'", response.text)
    assert hx_vals
    with_q = 0
    for raw in hx_vals:
        parsed = json.loads(raw)
        if "q" in parsed:
            with_q += 1
            assert parsed["q"] == hostile_q
    assert with_q > 0


async def test_cross_origin_mutation_rejected(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    response = await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "5",
        },
        headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403
    conn: sqlite3.Connection = app.state.repo.conn
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


async def test_edit_transaction_updates_amount(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    pocket = provision_card["pockets"]["USD"]
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "5",
            "tx_date": "2026-12-12",
        },
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tx_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    response = await client.patch(
        f"/transactions/{tx_id}",
        data={
            "amount": "8",
            "pocket_id": pocket,
            "tx_date": "2026-12-12",
            "note": "edited",
            "month": "2026-12",
        },
    )
    assert response.status_code == 200
    assert balance(pocket) == 92_00
    row = conn.execute(
        "SELECT amount_minor, note FROM transactions WHERE id = ?", (tx_id,)
    ).fetchone()
    assert (row["amount_minor"], row["note"]) == (8_00, "edited")


async def test_edit_transfer_rejects_destination_overdraw(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    source = provision_card["pockets"]["USD"]
    dest = provision_card["pockets"]["KZT"]
    await client.post(
        "/transactions/transfer",
        data={
            "source_pocket_id": source,
            "dest_pocket_id": dest,
            "out_amount": "10",
            "in_amount": "20 000",
            "tx_date": "2026-12-12",
            "note": "convert",
        },
    )
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": dest,
            "amount": "15 000",
            "tx_date": "2026-12-12",
        },
    )
    conn: sqlite3.Connection = app.state.repo.conn
    in_leg = conn.execute(
        "SELECT id, amount_minor FROM transactions WHERE kind = 'transfer_in'"
    ).fetchone()
    # Lowering in_amount after spending received funds would overdraw destination
    response = await client.patch(
        f"/transactions/{in_leg['id']}",
        data={
            "out_amount": "10",
            "in_amount": "4 000",
            "tx_date": "2026-12-12",
        },
    )
    assert response.status_code == 422
    legs = conn.execute(
        "SELECT kind, amount_minor FROM transactions WHERE kind LIKE 'transfer%' ORDER BY kind"
    ).fetchall()
    assert [leg["amount_minor"] for leg in legs] == [2_000_000, 1_000]
    assert balance(dest) == 750_050


async def test_quick_add_partial_tabs(
    client: AsyncClient,
    provision_card: dict,
):
    import re

    def _is_active_tab(html: str, tab_id: str) -> bool:
        tag_match = re.search(rf'<[^>]*\bid="{re.escape(tab_id)}"[^>]*>', html)
        if not tag_match:
            return False
        class_match = re.search(r'\bclass="([^"]*)"', tag_match.group(0))
        return bool(class_match and "is-active" in class_match.group(1).split())

    usd = provision_card["pockets"]["USD"]
    spent = await client.get("/partials/quick-add", params={"tab": "spent", "pocket_id": usd})
    assert spent.status_code == 200
    assert 'id="panel-spent"' in spent.text
    assert _is_active_tab(spent.text, "tab-spent")
    assert f'value="{usd}"' in spent.text
    transfer = await client.get("/partials/quick-add", params={"tab": "transfer", "pocket_id": usd})
    assert transfer.status_code == 200
    assert 'id="panel-transfer"' in transfer.text
    assert _is_active_tab(transfer.text, "tab-transfer")
    fallback = await client.get("/partials/quick-add", params={"tab": "bogus"})
    assert fallback.status_code == 200
    assert _is_active_tab(fallback.text, "tab-spent")


async def test_quick_add_partial_zero_cards(client: AsyncClient):
    r = await client.get("/partials/quick-add")
    assert r.status_code == 200
    assert "Add a card and currency pocket first" in r.text


async def test_transfer_validation_errors(
    client: AsyncClient,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    kzt = provision_card["pockets"]["KZT"]
    same = await client.post(
        "/transactions/transfer",
        data={
            "source_pocket_id": usd,
            "dest_pocket_id": usd,
            "out_amount": "10",
            "in_amount": "10",
            "tx_date": "2026-12-12",
        },
    )
    assert same.status_code == 422
    over = await client.post(
        "/transactions/transfer",
        data={
            "source_pocket_id": usd,
            "dest_pocket_id": kzt,
            "out_amount": "9999",
            "in_amount": "100",
            "tx_date": "2026-12-12",
        },
    )
    assert over.status_code == 422
    assert "Not enough balance" in over.text
    await client.patch(f"/pockets/{kzt}", data={"archive": "1"})
    archived = await client.post(
        "/transactions/transfer",
        data={
            "source_pocket_id": usd,
            "dest_pocket_id": kzt,
            "out_amount": "5",
            "in_amount": "100",
            "tx_date": "2026-12-12",
        },
    )
    assert archived.status_code == 422


async def test_create_transaction_from_transactions_page_swaps_tx_oob(
    client: AsyncClient,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    response = await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": usd,
            "amount": "5",
            "tx_date": "2026-12-12",
        },
        headers={"hx-current-url": "http://localhost/transactions?month=2026-12"},
    )
    assert response.status_code == 200
    assert response.headers.get("hx-refresh") is None
    assert 'id="tx-rows"' in response.text
    assert 'id="tx-summary"' in response.text
    assert response.text.count('hx-swap-oob="true"') == 2
    assert 'id="hero"' not in response.text
    assert "Expense saved" in response.headers["hx-trigger"]
    assert "closeModal" in response.headers["hx-trigger"]


async def test_transaction_search_escapes_like_wildcards(
    client: AsyncClient,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": usd,
            "amount": "5",
            "note": "100% real_deal \\ok",
            "tx_date": "2026-12-12",
        },
    )
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": usd,
            "amount": "6",
            "note": "1000 realXdeal plain",
            "tx_date": "2026-12-12",
        },
    )
    for needle in ("100%", "real_deal", "\\ok"):
        r = await client.get("/transactions", params={"month": "2026-12", "q": needle})
        assert r.status_code == 200
        assert "100% real_deal" in r.text
        assert "1000 realXdeal plain" not in r.text


async def test_create_transfer_from_transactions_page_swaps_tx_oob(
    client: AsyncClient,
    provision_card: dict,
):
    source = provision_card["pockets"]["USD"]
    dest = provision_card["pockets"]["KZT"]
    response = await client.post(
        "/transactions/transfer",
        data={
            "source_pocket_id": source,
            "dest_pocket_id": dest,
            "out_amount": "10",
            "in_amount": "5 000",
            "tx_date": "2026-12-12",
        },
        headers={"hx-current-url": "http://localhost/transactions?month=2026-12"},
    )
    assert response.status_code == 200
    assert response.headers.get("hx-refresh") is None
    assert 'id="tx-rows"' in response.text
    assert 'id="tx-summary"' in response.text
    assert response.text.count('hx-swap-oob="true"') == 2
    assert 'id="hero"' not in response.text
    assert "Transfer saved" in response.headers["hx-trigger"]
    assert "closeModal" in response.headers["hx-trigger"]


async def test_create_transaction_from_settings_skips_hero_oob(
    client: AsyncClient,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    response = await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": usd,
            "amount": "5",
            "tx_date": "2026-12-12",
        },
        headers={"hx-current-url": "http://localhost/settings"},
    )
    assert response.status_code == 200
    assert 'id="hero"' not in response.text
    assert response.headers.get("hx-refresh") is None
    assert "Expense saved" in response.headers["hx-trigger"]


async def test_edit_and_delete_from_transactions_page_skip_hero_and_cards(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": usd,
            "amount": "10",
            "tx_date": "2026-12-12",
            "note": "lunch",
        },
    )
    tx_id = app.state.repo.conn.execute(
        "SELECT id FROM transactions WHERE note = 'lunch'"
    ).fetchone()["id"]
    headers = {"hx-current-url": "http://localhost/transactions?month=2026-12"}

    edited = await client.patch(
        f"/transactions/{tx_id}",
        data={
            "pocket_id": usd,
            "amount": "12",
            "tx_date": "2026-12-12",
            "note": "lunch edited",
            "month": "2026-12",
        },
        headers=headers,
    )
    assert edited.status_code == 200
    assert 'id="tx-rows"' in edited.text
    assert 'id="tx-summary"' in edited.text
    assert edited.text.count('hx-swap-oob="true"') == 2
    assert 'id="hero"' not in edited.text
    assert 'id="cards-section"' not in edited.text

    deleted = await client.request(
        "DELETE",
        f"/transactions/{tx_id}",
        data={"month": "2026-12"},
        headers=headers,
    )
    assert deleted.status_code == 200
    assert 'id="tx-rows"' in deleted.text
    assert 'id="tx-summary"' in deleted.text
    assert deleted.text.count('hx-swap-oob="true"') == 2
    assert 'id="hero"' not in deleted.text
    assert 'id="cards-section"' not in deleted.text


async def test_adjustment_row_omits_edit_button(
    client: AsyncClient,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    reconciled = await client.post(
        f"/pockets/{usd}/reconcile",
        data={"target_balance": "125", "note": "reconcile check"},
    )
    assert reconciled.status_code == 200
    month = date.today().strftime("%Y-%m")
    page = await client.get("/transactions", params={"month": month})
    assert page.status_code == 200
    note_idx = page.text.find("reconcile check")
    assert note_idx != -1
    start = page.text.rfind("<tr", 0, note_idx)
    end = page.text.find("</tr>", note_idx)
    assert start != -1 and end != -1
    row_html = page.text[start:end]
    assert "/partials/tx-edit/" not in row_html
    assert "hx-delete=" in row_html
    assert "Delete" in row_html


pytestmark = pytest.mark.integration
