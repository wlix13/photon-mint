import re
import sqlite3
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient


async def _create_item(
    client: AsyncClient,
    pocket_id: str,
    name="Netflix",
    **overrides,
):
    payload = {
        "name": name,
        "pocket_id": pocket_id,
        "billing_amount": "10.00",
        "billing_currency": "USD",
        "interval_count": "1",
        "interval_unit": "month",
        "next_due_date": (date.today() + timedelta(days=3)).isoformat(),
        "auto_confirm": "",
        "tag_ids": [],
        "metadata_keys": ["provider"],
        "metadata_values": ["Hetzner"],
    }
    payload.update(overrides)
    return await client.post(
        "/recurring",
        data=payload,
    )


async def test_recurring_page_lists_items(client: AsyncClient, provision_card: dict):
    pocket = provision_card["pockets"]["USD"]
    response = await _create_item(client, pocket)
    assert response.status_code == 200
    assert "Recurring item added" in response.headers["hx-trigger"]
    assert 'id="recurring-list"' in response.text
    assert "Netflix" in response.text
    assert "Monthly" in response.text
    assert "provider: Hetzner" in response.text

    page = await client.get("/recurring")
    assert page.status_code == 200
    assert "Normalized Monthly Burn" in page.text
    assert "10.00 USD" in page.text
    assert "10.00/mo" in page.text


async def test_recurring_variable_item_rejects_auto_confirm(
    client: AsyncClient, provision_card: dict
):
    pocket = provision_card["pockets"]["USD"]
    response = await _create_item(
        client,
        pocket,
        auto_confirm="on",
        billing_amount="",
    )
    assert response.status_code == 422
    assert "Variable items require Prompt mode" in response.text


async def test_recurring_cross_currency_rejects_auto_confirm(
    client: AsyncClient, provision_card: dict
):
    pocket = provision_card["pockets"]["USD"]
    response = await _create_item(
        client,
        pocket,
        auto_confirm="on",
        billing_currency="EUR",
    )
    assert response.status_code == 422
    assert "Cross-currency items require Prompt mode" in response.text


async def test_push_routes_and_email_senders(client: AsyncClient, app: FastAPI):
    from config import Config
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from infra.webpush import b64u_encode
    from web.routes_push import MAX_PUSH_SUBSCRIPTIONS

    key_resp = await client.get("/push/vapid-public-key")
    assert key_resp.status_code == 200
    assert key_resp.json()["configured"] is False

    unavail_test = await client.post("/push/test")
    assert unavail_test.status_code == 200
    assert unavail_test.json()["status"] == "unavailable"

    bad_sub = await client.post(
        "/push/subscribe",
        json={
            "endpoint": "https://evil.example.com/push",
            "keys": {"p256dh": "x", "auth": "y"},
        },
    )
    assert bad_sub.status_code == 422

    valid_pub = b64u_encode(b"\x04" + b"\x11" * 64)
    valid_auth = b64u_encode(b"\x22" * 16)
    for i in range(MAX_PUSH_SUBSCRIPTIONS):
        r = await client.post(
            "/push/subscribe",
            json={
                "endpoint": f"https://fcm.googleapis.com/fcm/send/dev-{i}",
                "keys": {"p256dh": valid_pub, "auth": valid_auth},
            },
        )
        assert r.status_code == 200
        assert r.json()["count"] == i + 1
    upsert_at_cap = await client.post(
        "/push/subscribe",
        json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/dev-0",
            "keys": {"p256dh": valid_pub, "auth": valid_auth},
        },
    )
    assert upsert_at_cap.status_code == 200
    assert upsert_at_cap.json()["count"] == MAX_PUSH_SUBSCRIPTIONS
    over_cap = await client.post(
        "/push/subscribe",
        json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/dev-overflow",
            "keys": {"p256dh": valid_pub, "auth": valid_auth},
        },
    )
    assert over_cap.status_code == 422

    other_user, other_ws = await app.state.repo.provision_user("other@local.test")
    other_ep = "https://fcm.googleapis.com/fcm/send/other-user"
    await app.state.repo.upsert_push_subscription(
        other_ws.id, other_user.id, other_ep, valid_pub, valid_auth, "ua"
    )
    cross_unsub = await client.post("/push/unsubscribe", json={"endpoint": other_ep})
    assert cross_unsub.status_code == 200
    assert await app.state.repo.count_push_subscriptions(other_ws.id) == 1

    own_unsub = await client.post(
        "/push/unsubscribe",
        json={"endpoint": "https://fcm.googleapis.com/fcm/send/dev-0"},
    )
    assert own_unsub.status_code == 200
    assert own_unsub.json()["count"] == MAX_PUSH_SUBSCRIPTIONS - 1

    assert (
        await client.post("/settings/email-senders", data={"allowed_senders": "not-an-email"})
    ).status_code == 422
    too_many = "\n".join(f"s{i}@example.com" for i in range(11))
    assert (
        await client.post("/settings/email-senders", data={"allowed_senders": too_many})
    ).status_code == 422

    senders_resp = await client.post(
        "/settings/email-senders",
        data={"allowed_senders": "billing@hetzner.com\nreceipts@kaspi.kz"},
    )
    assert senders_resp.status_code == 200
    assert "Allowed senders saved" in senders_resp.headers["hx-trigger"]

    priv = ec.generate_private_key(ec.SECP256R1())
    pub_b64 = b64u_encode(
        priv.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    )
    priv_b64 = b64u_encode(priv.private_numbers().private_value.to_bytes(32, "big"))
    app.state.config = Config(
        environment="local",
        dev_user_email="dev@local.test",
        email_domain="receipts.example.com",
        vapid_public_key=pub_b64,
        vapid_private_key=priv_b64,
        vapid_subject="mailto:ops@example.com",
    )
    page = await client.get("/settings")
    assert page.status_code == 200
    assert "billing@hetzner.com" in page.text
    pair = await app.state.repo.get_user_and_workspace_by_email("dev@local.test")
    assert pair is not None
    _dev_user, dev_ws = pair
    inbox_token = dev_ws.inbox_token
    alias_match = re.search(r'value="([^"]+)"[^>]*data-email-alias', page.text)
    assert alias_match is not None
    assert alias_match.group(1) == f"rcpt-{inbox_token}@receipts.example.com"
    assert pub_b64 in page.text

    clear_resp = await client.post("/settings/email-senders", data={"allowed_senders": ""})
    assert clear_resp.status_code == 200
    stored = app.state.repo.conn.execute(
        "SELECT allowed_senders_json FROM workspaces WHERE id = ?",
        (dev_ws.id,),
    ).fetchone()["allowed_senders_json"]
    assert stored == "[]"


async def test_card_match_hints_notify_days_and_backup_export(
    client: AsyncClient,
    app: FastAPI,
):
    create_card_resp = await client.post(
        "/cards",
        data={
            "name": "Kaspi Gold",
            "institution": "Kaspi",
            "match_hints": "4321, Kaspi",
            "color_hex": "#38bdf8",
            "include_in_total": "on",
            "pocket_currency": ["KZT"],
            "pocket_balance": ["10000.00"],
        },
    )
    assert create_card_resp.status_code == 200
    conn: sqlite3.Connection = app.state.repo.conn
    card_row = conn.execute(
        "SELECT id, match_hints FROM cards WHERE name = 'Kaspi Gold'"
    ).fetchone()
    assert card_row["match_hints"] == "4321, Kaspi"
    pocket_id = conn.execute(
        "SELECT id FROM pockets WHERE card_id = ?",
        (card_row["id"],),
    ).fetchone()["id"]

    patch_card_resp = await client.patch(
        f"/cards/{card_row['id']}",
        data={
            "name": "Kaspi Gold",
            "institution": "Kaspi",
            "match_hints": "9999, Kaspi",
            "color_hex": "#38bdf8",
            "include_in_total": "on",
            "sort_order": "0",
        },
    )
    assert patch_card_resp.status_code == 200
    assert (
        conn.execute("SELECT match_hints FROM cards WHERE id = ?", (card_row["id"],)).fetchone()[
            "match_hints"
        ]
        == "9999, Kaspi"
    )

    rec_resp = await _create_item(
        client,
        pocket_id,
        name="Hosting",
        billing_currency="KZT",
        notify_days_before="5",
    )
    assert rec_resp.status_code == 200
    rec_row = conn.execute(
        "SELECT id, notify_days_before FROM recurring_items WHERE name = 'Hosting'"
    ).fetchone()
    assert rec_row["notify_days_before"] == 5

    rec_patch_base = {
        "name": "Hosting",
        "pocket_id": pocket_id,
        "billing_amount": "10.00",
        "billing_currency": "KZT",
        "interval_count": "1",
        "interval_unit": "month",
        "next_due_date": (date.today() + timedelta(days=3)).isoformat(),
        "auto_confirm": "",
        "is_active": "on",
    }
    patch_rec_resp = await client.patch(
        f"/recurring/{rec_row['id']}",
        data=rec_patch_base | {"notify_days_before": "2"},
    )
    assert patch_rec_resp.status_code == 200
    assert (
        conn.execute(
            "SELECT notify_days_before FROM recurring_items WHERE id = ?",
            (rec_row["id"],),
        ).fetchone()["notify_days_before"]
        == 2
    )

    assert (
        await _create_item(
            client, pocket_id, name="Bad0", billing_currency="KZT", notify_days_before="0"
        )
    ).status_code == 422
    assert (
        await _create_item(
            client, pocket_id, name="Bad91", billing_currency="KZT", notify_days_before="91"
        )
    ).status_code == 422

    backup = await client.get("/export/backup.json")
    assert backup.status_code == 200
    payload = backup.json()
    assert "push_subscriptions" not in payload
    assert payload["cards"][0]["match_hints"] == "9999, Kaspi"
    assert payload["recurring_items"][0]["notify_days_before"] == 2

    clear_notify = await client.patch(
        f"/recurring/{rec_row['id']}",
        data=rec_patch_base | {"notify_days_before": ""},
    )
    assert clear_notify.status_code == 200
    assert (
        conn.execute(
            "SELECT notify_days_before FROM recurring_items WHERE id = ?",
            (rec_row["id"],),
        ).fetchone()["notify_days_before"]
        is None
    )


async def test_recurring_tag_filter(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    await client.post(
        "/tags",
        data={"name": "servers", "color_hex": "#a78bfa"},
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tag_id = conn.execute("SELECT id FROM recurring_tags WHERE name = 'servers'").fetchone()["id"]
    await _create_item(
        client,
        pocket,
        name="Tagged",
        tag_ids=[tag_id],
    )
    await _create_item(
        client,
        pocket,
        name="Untagged",
    )

    page = await client.get(
        "/recurring",
        params={"tag_id": tag_id},
    )
    assert page.status_code == 200
    assert "Tagged" in page.text
    assert "Untagged" not in page.text


async def test_recurring_edit_and_delete(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    await _create_item(
        client,
        pocket,
        name="Editable",
    )
    conn: sqlite3.Connection = app.state.repo.conn
    item_id = conn.execute("SELECT id FROM recurring_items WHERE name = 'Editable'").fetchone()[
        "id"
    ]

    modal = await client.get(f"/partials/recurring-edit/{item_id}")
    assert modal.status_code == 200
    assert "Edit Recurring" in modal.text

    response = await client.patch(
        f"/recurring/{item_id}",
        data={
            "name": "Edited",
            "pocket_id": pocket,
            "billing_amount": "12.00",
            "billing_currency": "USD",
            "interval_count": "3",
            "interval_unit": "month",
            "next_due_date": (date.today() + timedelta(days=10)).isoformat(),
            "is_active": "on",
        },
    )
    assert response.status_code == 200
    row = conn.execute(
        "SELECT name, billing_amount_minor, interval_count FROM recurring_items WHERE id = ?",
        (item_id,),
    ).fetchone()
    assert (
        row["name"],
        row["billing_amount_minor"],
        row["interval_count"],
    ) == (
        "Edited",
        12_00,
        3,
    )

    response = await client.request(
        "DELETE",
        f"/recurring/{item_id}",
    )
    assert response.status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM recurring_items").fetchone()[0] == 0


async def test_recurring_delete_after_cron_soft_deactivates(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    pocket = provision_card["pockets"]["USD"]
    await _create_item(
        client,
        pocket,
        name="Auto",
        auto_confirm="on",
        next_due_date=date.today().isoformat(),
    )
    repo = app.state.repo
    await process_recurring_due(
        repo,
        fetch_text=None,
    )
    conn: sqlite3.Connection = repo.conn
    item_id = conn.execute("SELECT id FROM recurring_items WHERE name = 'Auto'").fetchone()["id"]
    response = await client.request(
        "DELETE",
        f"/recurring/{item_id}",
    )
    assert response.status_code == 200
    row = conn.execute(
        "SELECT is_active FROM recurring_items WHERE id = ?",
        (item_id,),
    ).fetchone()
    assert row["is_active"] == 0


async def test_dashboard_shows_inbox_banner_and_burn(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    pocket = provision_card["pockets"]["USD"]
    await _create_item(
        client,
        pocket,
        name="Prompt Bill",
        billing_amount="0",
        next_due_date=date.today().isoformat(),
    )
    await process_recurring_due(
        app.state.repo,
        fetch_text=None,
    )

    page = await client.get("/")
    assert page.status_code == 200
    assert "Needs Attention (1)" in page.text
    assert "Prompt Bill" in page.text
    assert "Recurring burn / mo" in page.text


async def test_inbox_confirm_edits_and_confirms(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    pocket = provision_card["pockets"]["USD"]
    await _create_item(
        client,
        pocket,
        name="Prompt Bill",
        billing_amount="8.00",
        next_due_date=date.today().isoformat(),
    )
    await process_recurring_due(
        app.state.repo,
        fetch_text=None,
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tx_id = conn.execute("SELECT id FROM transactions WHERE status = 'pending'").fetchone()["id"]

    response = await client.post(
        f"/inbox/{tx_id}/confirm",
        data={
            "amount": "7.50",
            "pocket_id": pocket,
            "tx_date": date.today().isoformat(),
        },
    )
    assert response.status_code == 200
    assert "Transaction confirmed" in response.headers["hx-trigger"]
    row = conn.execute(
        "SELECT status, amount_minor FROM transactions WHERE id = ?", (tx_id,)
    ).fetchone()
    assert (row["status"], row["amount_minor"]) == ("confirmed", 7_50)
    assert "Needs Attention" not in response.text


async def test_inbox_confirm_insufficient_balance_422(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    pocket = provision_card["pockets"]["KZT"]
    await _create_item(
        client,
        pocket,
        name="KZT Bill",
        billing_amount="50.00",
        billing_currency="KZT",
        next_due_date=date.today().isoformat(),
    )
    await process_recurring_due(
        app.state.repo,
        fetch_text=None,
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tx_id = conn.execute("SELECT id FROM transactions WHERE status = 'pending'").fetchone()["id"]

    response = await client.post(
        f"/inbox/{tx_id}/confirm",
        data={
            "amount": "999999",
            "pocket_id": pocket,
            "tx_date": date.today().isoformat(),
        },
    )
    assert response.status_code == 422
    assert "Not enough balance" in response.text
    row = conn.execute(
        "SELECT status FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    assert row["status"] == "pending"


async def test_inbox_skip_removes_pending(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    pocket = provision_card["pockets"]["USD"]
    await _create_item(
        client,
        pocket,
        name="Skippable",
        billing_amount="5.00",
        next_due_date=date.today().isoformat(),
    )
    await process_recurring_due(
        app.state.repo,
        fetch_text=None,
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tx_id = conn.execute("SELECT id FROM transactions WHERE status = 'pending'").fetchone()["id"]

    response = await client.post(f"/inbox/{tx_id}/skip")
    assert response.status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


async def test_inbox_cancel_stops_recurring(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    pocket = provision_card["pockets"]["USD"]
    await _create_item(
        client,
        pocket,
        name="Stoppable",
        billing_amount="5.00",
        next_due_date=date.today().isoformat(),
    )
    await process_recurring_due(
        app.state.repo,
        fetch_text=None,
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tx_id = conn.execute("SELECT id FROM transactions WHERE status = 'pending'").fetchone()["id"]

    response = await client.post(f"/inbox/{tx_id}/cancel-recurring")
    assert response.status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
    item = conn.execute("SELECT is_active FROM recurring_items WHERE name = 'Stoppable'").fetchone()
    assert item["is_active"] == 0


async def test_recurring_create_rejects_unknown_category_and_tags(
    client: AsyncClient,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    response = await _create_item(
        client,
        pocket,
        category_id="00000000-0000-0000-0000-000000000000",
        tag_ids=["11111111-1111-1111-1111-111111111111"],
    )
    assert response.status_code == 422
    assert "Unknown category" in response.text


async def test_inbox_confirm_rejects_unknown_category(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    pocket = provision_card["pockets"]["USD"]
    await _create_item(
        client,
        pocket,
        name="Categorized",
        billing_amount="5.00",
        next_due_date=date.today().isoformat(),
    )
    await process_recurring_due(
        app.state.repo,
        fetch_text=None,
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tx_id = conn.execute("SELECT id FROM transactions WHERE status = 'pending'").fetchone()["id"]

    response = await client.post(
        f"/inbox/{tx_id}/confirm",
        data={
            "amount": "5.00",
            "pocket_id": pocket,
            "tx_date": date.today().isoformat(),
            "category_id": "00000000-0000-0000-0000-000000000000",
        },
    )
    assert response.status_code == 422
    assert "Unknown category" in response.text
    row = conn.execute(
        "SELECT status FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    assert row["status"] == "pending"


async def test_toggle_auto_preserves_metadata_tags_and_category(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    conn: sqlite3.Connection = app.state.repo.conn
    cat_id = conn.execute("SELECT id FROM categories LIMIT 1").fetchone()["id"]
    tag_id = conn.execute("SELECT id FROM recurring_tags LIMIT 1").fetchone()["id"]
    await client.post(
        "/recurring",
        data={
            "name": "Server Bill",
            "pocket_id": pocket,
            "category_id": cat_id,
            "billing_amount": "15.00",
            "billing_currency": "USD",
            "interval_count": "1",
            "interval_unit": "month",
            "next_due_date": date.today().isoformat(),
            "tag_ids": [tag_id],
            "metadata_keys": ["provider"],
            "metadata_values": ["Hetzner"],
        },
    )
    item_id = conn.execute("SELECT id FROM recurring_items WHERE name = 'Server Bill'").fetchone()[
        "id"
    ]
    response = await client.post(f"/recurring/{item_id}/toggle-auto")
    assert response.status_code == 200
    row = conn.execute(
        "SELECT auto_confirm, category_id, metadata_json, is_active"
        " FROM recurring_items WHERE id = ?",
        (item_id,),
    ).fetchone()
    assert row["auto_confirm"] == 1
    assert row["category_id"] == cat_id
    assert '"provider": "Hetzner"' in row["metadata_json"]
    assert row["is_active"] == 1
    tags = conn.execute(
        "SELECT tag_id FROM recurring_item_tags WHERE recurring_item_id = ?",
        (item_id,),
    ).fetchall()
    assert [t["tag_id"] for t in tags] == [tag_id]


async def test_inbox_confirm_preserves_category_and_updates_currency(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    from infra.cron import process_recurring_due

    usd_pocket = provision_card["pockets"]["USD"]
    kzt_pocket = provision_card["pockets"]["KZT"]
    conn: sqlite3.Connection = app.state.repo.conn
    cat_id = conn.execute("SELECT id FROM categories LIMIT 1").fetchone()["id"]
    await client.post(
        "/recurring",
        data={
            "name": "Domain",
            "pocket_id": usd_pocket,
            "category_id": cat_id,
            "billing_amount": "10.00",
            "billing_currency": "USD",
            "interval_count": "1",
            "interval_unit": "month",
            "next_due_date": date.today().isoformat(),
        },
    )
    await process_recurring_due(app.state.repo, fetch_text=None)
    tx_id = conn.execute("SELECT id FROM transactions WHERE status = 'pending'").fetchone()["id"]
    response = await client.post(
        f"/inbox/{tx_id}/confirm",
        data={
            "amount": "500.00",
            "pocket_id": kzt_pocket,
            "tx_date": date.today().isoformat(),
        },
    )
    assert response.status_code == 200
    row = conn.execute(
        "SELECT category_id, pocket_id, currency, amount_minor FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    assert (row["category_id"], row["pocket_id"], row["currency"], row["amount_minor"]) == (
        cat_id,
        kzt_pocket,
        "KZT",
        500_00,
    )


async def test_recurring_mismatched_metadata_returns_422(
    client: AsyncClient,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    response = await client.post(
        "/recurring",
        data={
            "name": "Bad Meta",
            "pocket_id": pocket,
            "billing_amount": "5.00",
            "billing_currency": "USD",
            "interval_count": "1",
            "interval_unit": "month",
            "next_due_date": date.today().isoformat(),
            "metadata_keys": ["a", "b"],
            "metadata_values": ["1"],
        },
    )
    assert response.status_code == 422


async def test_recurring_toggle_active_and_archived_pocket_guard(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    kzt = provision_card["pockets"]["KZT"]
    await _create_item(client, usd, name="Toggleable")
    conn: sqlite3.Connection = app.state.repo.conn
    item_id = conn.execute("SELECT id FROM recurring_items WHERE name = 'Toggleable'").fetchone()[
        "id"
    ]
    pause = await client.post(f"/recurring/{item_id}/toggle-active")
    assert pause.status_code == 200
    assert (
        conn.execute("SELECT is_active FROM recurring_items WHERE id = ?", (item_id,)).fetchone()[0]
        == 0
    )
    resume = await client.post(f"/recurring/{item_id}/toggle-active")
    assert resume.status_code == 200
    assert (
        conn.execute("SELECT is_active FROM recurring_items WHERE id = ?", (item_id,)).fetchone()[0]
        == 1
    )
    await client.patch(f"/pockets/{kzt}", data={"archive": "1"})
    blocked = await _create_item(client, kzt, name="OnArchived", billing_currency="KZT")
    assert blocked.status_code == 422


async def test_recurring_unbounded_interval_returns_422(
    client: AsyncClient,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    r_month = await _create_item(client, usd, interval_unit="month", interval_count="121")
    assert r_month.status_code == 422
    r_year = await _create_item(client, usd, interval_unit="year", interval_count="26")
    assert r_year.status_code == 422


async def test_recurring_toggle_auto_rejects_variable_and_inbox_race_404(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    await _create_item(client, usd, name="Variable", billing_amount="0")
    conn: sqlite3.Connection = app.state.repo.conn
    item_id = conn.execute("SELECT id FROM recurring_items WHERE name = 'Variable'").fetchone()[
        "id"
    ]
    r = await client.post(f"/recurring/{item_id}/toggle-auto")
    assert r.status_code == 422
    missing_confirm = await client.post(
        "/inbox/missing-id/confirm",
        data={"amount": "1", "pocket_id": usd, "tx_date": date.today().isoformat()},
    )
    assert missing_confirm.status_code == 404
    missing_skip = await client.post("/inbox/missing-id/skip")
    assert missing_skip.status_code == 404


async def test_inbox_confirm_income_succeeds_on_zero_balance_pocket(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
    balance,
):
    await client.post(
        f"/cards/{provision_card['card_id']}/pockets",
        data={"currency": "EUR", "initial_balance": "0"},
    )
    conn: sqlite3.Connection = app.state.repo.conn
    eur_pocket = conn.execute(
        "SELECT id FROM pockets WHERE card_id = ? AND currency = 'EUR'",
        (provision_card["card_id"],),
    ).fetchone()["id"]
    ws_id = conn.execute("SELECT id FROM workspaces LIMIT 1").fetchone()["id"]
    user_id = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
    tx_id = "pending-income-1"
    conn.execute(
        "INSERT INTO transactions"
        " (id, workspace_id, created_by_user_id, pocket_id, kind, amount_minor,"
        "  currency, tx_date, note, status, source)"
        " VALUES (?, ?, ?, ?, 'income', 4250, 'EUR', ?, 'Cashback', 'pending', 'email')",
        (tx_id, ws_id, user_id, eur_pocket, date.today().isoformat()),
    )

    response = await client.post(
        f"/inbox/{tx_id}/confirm",
        data={
            "amount": "42.50",
            "pocket_id": eur_pocket,
            "tx_date": date.today().isoformat(),
        },
    )
    assert response.status_code == 200
    row = conn.execute(
        "SELECT status, kind, amount_minor FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    assert (row["status"], row["kind"], row["amount_minor"]) == ("confirmed", "income", 42_50)
    assert balance(eur_pocket) == 42_50


async def test_inbox_confirm_updates_kind_and_clears_original_on_matching_pocket_currency(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    usd_pocket = provision_card["pockets"]["USD"]
    kzt_pocket = provision_card["pockets"]["KZT"]
    conn: sqlite3.Connection = app.state.repo.conn
    ws_id = conn.execute("SELECT id FROM workspaces LIMIT 1").fetchone()["id"]
    user_id = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
    cat_id = conn.execute("SELECT id FROM categories LIMIT 1").fetchone()["id"]
    tx_match = "pending-xcurr-match"
    tx_keep = "pending-xcurr-keep"
    today_iso = date.today().isoformat()
    conn.execute(
        "INSERT INTO transactions"
        " (id, workspace_id, created_by_user_id, pocket_id, category_id, kind, amount_minor,"
        "  currency, original_amount_minor, original_currency, tx_date, note, status, source)"
        " VALUES (?, ?, ?, ?, ?, 'expense', 500000, 'KZT', 1000, 'USD', ?, 'Order',"
        "  'pending', 'email')",
        (tx_match, ws_id, user_id, kzt_pocket, cat_id, today_iso),
    )
    conn.execute(
        "INSERT INTO transactions"
        " (id, workspace_id, created_by_user_id, pocket_id, kind, amount_minor, currency,"
        "  original_amount_minor, original_currency, tx_date, note, status, source)"
        " VALUES (?, ?, ?, ?, 'expense', 500000, 'KZT', 1000, 'USD', ?, 'Order',"
        "  'pending', 'email')",
        (tx_keep, ws_id, user_id, kzt_pocket, today_iso),
    )

    resp_match = await client.post(
        f"/inbox/{tx_match}/confirm",
        data={
            "amount": "10.00",
            "pocket_id": usd_pocket,
            "tx_date": today_iso,
            "kind": "income",
            "note": "",
            "category_id": "",
        },
    )
    assert resp_match.status_code == 200
    row_match = conn.execute(
        "SELECT status, kind, currency, amount_minor, note, category_id,"
        " original_amount_minor, original_currency"
        " FROM transactions WHERE id = ?",
        (tx_match,),
    ).fetchone()
    assert (
        row_match["status"],
        row_match["kind"],
        row_match["currency"],
        row_match["amount_minor"],
        row_match["note"],
        row_match["category_id"],
        row_match["original_amount_minor"],
        row_match["original_currency"],
    ) == ("confirmed", "income", "USD", 10_00, "", None, None, None)

    resp_keep = await client.post(
        f"/inbox/{tx_keep}/confirm",
        data={
            "amount": "200.00",
            "pocket_id": kzt_pocket,
            "tx_date": today_iso,
        },
    )
    assert resp_keep.status_code == 200
    row_keep = conn.execute(
        "SELECT currency, original_amount_minor, original_currency FROM transactions WHERE id = ?",
        (tx_keep,),
    ).fetchone()
    assert (
        row_keep["currency"],
        row_keep["original_amount_minor"],
        row_keep["original_currency"],
    ) == ("KZT", 10_00, "USD")


async def test_inbox_confirm_rejects_invalid_kind_422(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    usd_pocket = provision_card["pockets"]["USD"]
    conn: sqlite3.Connection = app.state.repo.conn
    ws_id = conn.execute("SELECT id FROM workspaces LIMIT 1").fetchone()["id"]
    user_id = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
    tx_id = "pending-bad-kind"
    conn.execute(
        "INSERT INTO transactions"
        " (id, workspace_id, created_by_user_id, pocket_id, kind, amount_minor,"
        "  currency, tx_date, note, status, source)"
        " VALUES (?, ?, ?, ?, 'expense', 500, 'USD', ?, 'Test', 'pending', 'email')",
        (tx_id, ws_id, user_id, usd_pocket, date.today().isoformat()),
    )

    response = await client.post(
        f"/inbox/{tx_id}/confirm",
        data={
            "amount": "5.00",
            "pocket_id": usd_pocket,
            "tx_date": date.today().isoformat(),
            "kind": "adjustment",
        },
    )
    assert response.status_code == 422
    row = conn.execute(
        "SELECT status FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    assert row["status"] == "pending"


async def test_inbox_preserves_and_clears_archived_category(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    usd_pocket = provision_card["pockets"]["USD"]
    conn: sqlite3.Connection = app.state.repo.conn
    pair = await app.state.repo.get_user_and_workspace_by_email("dev@local.test")
    assert pair is not None
    user, ws = pair
    cat_id = "cat-archived-inbox"
    conn.execute(
        "INSERT INTO categories (id, workspace_id, name, kind, is_archived)"
        " VALUES (?, ?, 'Legacy', 'expense', 1)",
        (cat_id, ws.id),
    )
    today = date.today().isoformat()
    for tx_id in ("pending-keep-arch", "pending-clear-arch"):
        conn.execute(
            "INSERT INTO transactions"
            " (id, workspace_id, created_by_user_id, pocket_id, category_id, kind,"
            "  amount_minor, currency, tx_date, note, status, source)"
            " VALUES (?, ?, ?, ?, ?, 'expense', 500, 'USD', ?, 'Test', 'pending', 'email')",
            (tx_id, ws.id, user.id, usd_pocket, cat_id, today),
        )

    page = await client.get("/")
    assert page.status_code == 200
    assert f'<option value="{cat_id}" selected>Legacy (archived)</option>' in page.text

    keep_resp = await client.post(
        "/inbox/pending-keep-arch/confirm",
        data={"amount": "5.00", "pocket_id": usd_pocket, "tx_date": today, "category_id": cat_id},
    )
    assert keep_resp.status_code == 200
    kept = conn.execute(
        "SELECT status, category_id FROM transactions WHERE id = 'pending-keep-arch'"
    ).fetchone()
    assert (kept["status"], kept["category_id"]) == ("confirmed", cat_id)

    clear_resp = await client.post(
        "/inbox/pending-clear-arch/confirm",
        data={"amount": "5.00", "pocket_id": usd_pocket, "tx_date": today, "category_id": ""},
    )
    assert clear_resp.status_code == 200
    cleared = conn.execute(
        "SELECT status, category_id FROM transactions WHERE id = 'pending-clear-arch'"
    ).fetchone()
    assert (cleared["status"], cleared["category_id"]) == ("confirmed", None)


pytestmark = pytest.mark.integration
