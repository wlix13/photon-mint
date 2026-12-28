import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from config import Config
from fastapi import FastAPI
from httpx import AsyncClient

FIXTURE = Path(__file__).parent / "fixtures" / "nbk_20261212.xml"


def nbk_fetch_for(rate_date: str):
    (
        year,
        month,
        day,
    ) = rate_date.split("-")
    url = f"https://nationalbank.kz/rss/get_rates.cfm?fdate={day}.{month}.{year}"
    body = FIXTURE.read_text()

    async def _fetch(url_requested, headers):
        assert url_requested == url
        assert headers == {}
        return 200, body

    return _fetch


async def test_preferences_update_currency_and_timezone(client: AsyncClient, app: FastAPI):
    response = await client.post(
        "/preferences", data={"display_currency": "KZT", "timezone": "Asia/Almaty"}
    )
    assert response.status_code == 200
    assert "Preferences saved" in response.headers["hx-trigger"]
    conn: sqlite3.Connection = app.state.repo.conn
    row = conn.execute("SELECT display_currency, timezone FROM users").fetchone()
    assert (row["display_currency"], row["timezone"]) == ("KZT", "Asia/Almaty")


async def test_preferences_invalid_timezone_returns_422(client: AsyncClient):
    response = await client.post(
        "/preferences", data={"display_currency": "USD", "timezone": "Mars/Olympus"}
    )
    assert response.status_code == 422
    assert "Unknown timezone" in response.text


async def test_fx_refresh_ingests_today(client: AsyncClient, app: FastAPI):
    app.state.fx_fetch = nbk_fetch_for(date.today().isoformat())
    response = await client.post("/fx/refresh")
    assert response.status_code == 200
    assert "Refreshed" in response.headers["hx-trigger"]
    conn: sqlite3.Connection = app.state.repo.conn
    count = conn.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0]
    assert count > 10
    sources = {
        row["source"] for row in conn.execute("SELECT DISTINCT source FROM fx_rates").fetchall()
    }
    assert sources == {"nbk"}


async def test_fx_refresh_throttled_within_an_hour(client: AsyncClient, app: FastAPI):
    app.state.fx_fetch = nbk_fetch_for(date.today().isoformat())
    first = await client.post("/fx/refresh")
    assert "Refreshed" in first.headers["hx-trigger"]
    second = await client.post("/fx/refresh")
    assert second.status_code == 200
    assert "Rates refreshed recently" in second.headers["hx-trigger"]


async def test_fx_refresh_without_fetcher_warns(client: AsyncClient, app: FastAPI):
    app.state.config = Config(
        environment="local",
        dev_user_email="dev@local.test",
    )
    response = await client.post("/fx/refresh")
    assert response.status_code == 200
    assert "No rates fetched" in response.headers["hx-trigger"]


async def test_quick_add_triggers_rate_prefetch(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    app.state.fx_fetch = nbk_fetch_for("2026-12-12")
    pocket = provision_card["pockets"]["USD"]
    response = await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "1",
            "tx_date": "2026-12-12",
        },
    )
    assert response.status_code == 200
    conn: sqlite3.Connection = app.state.repo.conn
    row = conn.execute("SELECT COUNT(*) FROM fx_rates WHERE rate_date = '2026-12-12'").fetchone()[0]
    assert row > 10


async def test_categories_crud(client: AsyncClient, app: FastAPI):
    response = await client.post(
        "/categories",
        data={"name": "Travel", "kind": "expense"},
    )
    assert response.status_code == 200
    assert "Travel" in response.text
    conn: sqlite3.Connection = app.state.repo.conn
    category = conn.execute("SELECT id FROM categories WHERE name = 'Travel'").fetchone()
    assert category is not None

    dup = await client.post(
        "/categories",
        data={"name": "Travel", "kind": "expense"},
    )
    assert dup.status_code == 422

    response = await client.patch(
        f"/categories/{category['id']}",
        data={
            "name": "Trips",
            "kind": "expense",
            "archive": "on",
        },
    )
    assert response.status_code == 200
    row = conn.execute(
        "SELECT name, is_archived FROM categories WHERE id = ?", (category["id"],)
    ).fetchone()
    assert (row["name"], row["is_archived"]) == ("Trips", 1)

    restored = await client.patch(
        f"/categories/{category['id']}",
        data={
            "name": "Trips",
            "kind": "expense",
            "archive": "0",
        },
    )
    assert restored.status_code == 200
    assert (
        conn.execute(
            "SELECT is_archived FROM categories WHERE id = ?",
            (category["id"],),
        ).fetchone()[0]
        == 0
    )


async def test_categories_invalid_kind_returns_422(client: AsyncClient):
    response = await client.post(
        "/categories",
        data={"name": "X", "kind": "weird"},
    )
    assert response.status_code == 422
    assert "Kind must be" in response.text


async def test_tags_crud(client: AsyncClient, app: FastAPI):
    await client.post(
        "/tags",
        data={"name": "servers", "color_hex": "#a78bfa"},
    )
    conn: sqlite3.Connection = app.state.repo.conn
    tag = conn.execute("SELECT id FROM recurring_tags WHERE name = 'servers'").fetchone()
    assert tag is not None

    response = await client.patch(
        f"/tags/{tag['id']}", data={"name": "vps", "color_hex": "#34d399"}
    )
    assert response.status_code == 200
    row = conn.execute(
        "SELECT name, color_hex FROM recurring_tags WHERE id = ?", (tag["id"],)
    ).fetchone()
    assert (row["name"], row["color_hex"]) == ("vps", "#34d399")

    response = await client.request(
        "DELETE",
        f"/tags/{tag['id']}",
    )
    assert response.status_code == 200
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM recurring_tags WHERE id = ?",
            (tag["id"],),
        ).fetchone()[0]
        == 0
    )


async def test_export_csv_contains_workspace_rows(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "12.50",
            "note": "coffee",
            "tx_date": "2026-12-12",
        },
    )
    response = await client.get("/export/transactions.csv")
    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]
    assert "attachment" in response.headers["content-disposition"]
    lines = response.text.strip().split("\n")
    assert lines[0] == (
        "tx_date,kind,card,institution,currency,amount,"
        "original_currency,original_amount,category,note,source"
    )
    assert any("coffee" in line and "12.50" in line for line in lines[1:])


async def test_export_csv_neutralizes_formula_prefixes(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    pocket = provision_card["pockets"]["USD"]
    await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": pocket,
            "amount": "12.50",
            "note": "=1+1",
            "tx_date": "2026-12-12",
        },
    )
    response = await client.get("/export/transactions.csv")
    assert response.status_code == 200
    assert any("'=1+1" in line for line in response.text.strip().split("\n")[1:])
    assert not any(
        line.split(",")[-2].startswith("=") for line in response.text.strip().split("\n")[1:]
    )


async def test_export_backup_json_shape(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    response = await client.get("/export/backup.json")
    assert response.status_code == 200
    data = json.loads(response.text)
    assert data["version"] == 1
    assert set(data) == {
        "version",
        "cards",
        "pockets",
        "categories",
        "recurring_tags",
        "recurring_items",
        "recurring_item_tags",
        "transactions",
    }
    assert len(data["cards"]) == 1
    assert {p["currency"] for p in data["pockets"]} == {"USD", "KZT"}
    assert data["pockets"][0]["opening_balance_minor"] >= 0
    assert len(data["categories"]) == 14


async def test_csv_safe_neutralizes_whitespace_prefixed_formulas():
    from web.routes_exports import csv_safe

    assert csv_safe("=SUM(A1)") == "'=SUM(A1)"
    assert csv_safe(" =SUM(A1)") == "' =SUM(A1)"
    assert csv_safe("\tcmd") == "'\tcmd"
    assert csv_safe("normal note") == "normal note"


async def test_historical_prefetch_does_not_block_today_fx_refresh(
    client: AsyncClient,
    app: FastAPI,
):
    from pathlib import Path

    fixture = (Path(__file__).parent / "fixtures" / "nbk_20261212.xml").read_text()

    async def fake_fetch(url: str, headers: dict[str, str]):
        return 200, fixture

    app.state.fx_fetch = fake_fetch
    conn: sqlite3.Connection = app.state.repo.conn
    conn.execute(
        "INSERT INTO fx_rates (rate_date, quote_currency, rate_per_usd, source)"
        " VALUES ('2020-01-01', 'EUR', 0.9, 'nbk')"
    )
    response = await client.post("/fx/refresh")
    assert response.status_code == 200
    assert "Refreshed" in response.headers["hx-trigger"]


async def test_delete_category_http_contracts(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    conn: sqlite3.Connection = app.state.repo.conn
    pocket = provision_card["pockets"]["USD"]
    ws_id = conn.execute("SELECT id FROM workspaces").fetchone()["id"]
    today = date.today().isoformat()

    # Unused archived category renders Delete button, deletes, frees name
    await client.post("/categories", data={"name": "Unused", "kind": "expense"})
    unused_id = conn.execute("SELECT id FROM categories WHERE name = 'Unused'").fetchone()["id"]
    active_del = await client.delete(f"/categories/{unused_id}")
    assert active_del.status_code == 422
    assert conn.execute("SELECT id FROM categories WHERE id = ?", [unused_id]).fetchone()

    await client.patch(
        f"/categories/{unused_id}",
        data={"name": "Unused", "kind": "expense", "archive": "1"},
    )
    settings = await client.get("/settings")
    assert f'hx-delete="/categories/{unused_id}"' in settings.text
    deleted = await client.delete(f"/categories/{unused_id}")
    assert deleted.status_code == 200
    assert "Category deleted" in deleted.headers["hx-trigger"]
    assert conn.execute("SELECT id FROM categories WHERE id = ?", [unused_id]).fetchone() is None
    recreated = await client.post("/categories", data={"name": "Unused", "kind": "expense"})
    assert recreated.status_code == 200

    # Archived category referenced by pending transaction rejected + disabled in UI
    await client.post("/categories", data={"name": "UsedTx", "kind": "expense"})
    used_tx_id = conn.execute("SELECT id FROM categories WHERE name = 'UsedTx'").fetchone()["id"]
    await client.patch(
        f"/categories/{used_tx_id}",
        data={"name": "UsedTx", "kind": "expense", "archive": "1"},
    )
    user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
    conn.execute(
        "INSERT INTO transactions (id, workspace_id, pocket_id, category_id, kind, amount_minor,"
        " currency, tx_date, status, source, created_by_user_id)"
        " VALUES ('tx-pend', ?, ?, ?, 'expense', 100, 'USD', ?, 'pending', 'web', ?)",
        [ws_id, pocket, used_tx_id, today, user_id],
    )
    blocked_tx = await client.delete(f"/categories/{used_tx_id}")
    assert blocked_tx.status_code == 422
    assert conn.execute("SELECT id FROM categories WHERE id = ?", [used_tx_id]).fetchone()
    settings = await client.get("/settings")
    assert "in use (1)" in settings.text
    assert f'hx-delete="/categories/{used_tx_id}"' not in settings.text

    # Archived category referenced by inactive recurring item rejected
    await client.post("/categories", data={"name": "UsedRec", "kind": "expense"})
    used_rec_id = conn.execute("SELECT id FROM categories WHERE name = 'UsedRec'").fetchone()["id"]
    await client.patch(
        f"/categories/{used_rec_id}",
        data={"name": "UsedRec", "kind": "expense", "archive": "1"},
    )
    conn.execute(
        "INSERT INTO recurring_items (id, workspace_id, pocket_id, category_id, name,"
        " billing_amount_minor, billing_currency, interval_unit, next_due_date, is_active)"
        " VALUES ('rec-off', ?, ?, ?, 'Old', 100, 'USD', 'month', ?, 0)",
        [ws_id, pocket, used_rec_id, today],
    )
    blocked_rec = await client.delete(f"/categories/{used_rec_id}")
    assert blocked_rec.status_code == 422
    assert conn.execute("SELECT id FROM categories WHERE id = ?", [used_rec_id]).fetchone()

    # Cross-workspace delete returns 404 and leaves foreign row intact
    _u2, ws2 = await app.state.repo.provision_user("other@local.test")
    await app.state.repo.create_category(ws2.id, "Foreign", "expense")
    foreign_id = conn.execute(
        "SELECT id FROM categories WHERE workspace_id = ? AND name = 'Foreign'", [ws2.id]
    ).fetchone()["id"]
    await app.state.repo.update_category(foreign_id, ws2.id, "Foreign", "expense", True)
    cross = await client.delete(f"/categories/{foreign_id}")
    assert cross.status_code == 404
    assert conn.execute("SELECT id FROM categories WHERE id = ?", [foreign_id]).fetchone()


async def test_fx_rates_table_on_settings_refresh_and_preferences(
    client: AsyncClient,
    app: FastAPI,
):
    today = date.today().isoformat()
    conn: sqlite3.Connection = app.state.repo.conn
    conn.execute(
        "INSERT INTO fx_rates (rate_date, quote_currency, rate_per_usd, source, fetched_at)"
        " VALUES (?, 'KZT', 500.0, 'freedomkz', '2026-12-12 08:15:00')",
        [today],
    )
    conn.execute(
        "INSERT INTO fx_rates (rate_date, quote_currency, rate_per_usd, source, fetched_at)"
        " VALUES (?, 'EUR', 0.8, 'nbk', '2026-12-12 08:15:00')",
        [today],
    )
    conn.execute(
        "INSERT INTO fx_rates (rate_date, quote_currency, rate_per_usd, source, fetched_at)"
        " VALUES (?, 'CHF', 0.88, 'nbk', '2026-12-12 08:15:00')",
        [today],
    )

    page = await client.get("/settings")
    assert page.status_code == 200
    assert "2026-12-12 08:15 UTC" in page.text
    assert "freedomkz" in page.text
    assert "nbk" in page.text
    assert "-&gt; USD" in page.text
    assert "500.00" in page.text
    assert "1.25" in page.text
    fx_all_start = page.text.find('data-collapse-key="fx-all"')
    assert fx_all_start != -1
    fx_all_html = page.text[fx_all_start : page.text.find("</details>", fx_all_start)]
    summary_html = fx_all_html[: fx_all_html.find("</summary>")]
    assert "1" in summary_html
    assert "CHF" in fx_all_html

    prefs = await client.post(
        "/preferences",
        data={"display_currency": "KZT", "timezone": "UTC"},
    )
    assert prefs.status_code == 200
    assert 'id="settings-fx"' in prefs.text
    assert 'hx-swap-oob="true"' in prefs.text
    assert "-&gt; KZT" in prefs.text
    assert "625.00" in prefs.text

    # Clear recent timestamp so /fx/refresh fetches NBK XML fixture
    conn.execute("UPDATE fx_rates SET fetched_at = '2020-01-01 00:00:00'")
    app.state.fx_fetch = nbk_fetch_for(today)
    refreshed = await client.post("/fx/refresh")
    assert refreshed.status_code == 200
    assert 'id="settings-fx"' in refreshed.text
    assert 'hx-swap-oob="true"' in refreshed.text
    assert "Refreshed" in refreshed.headers["hx-trigger"]
    assert 'data-collapse-key="fx-all"' in refreshed.text


async def test_fx_refresh_returns_rail_oob_and_skips_throttle_for_nbk_upgrade(
    client: AsyncClient,
    app: FastAPI,
):
    from datetime import UTC, datetime, timedelta

    today = date.today().isoformat()
    year, month, day = today.split("-")
    nbk_url = f"https://nationalbank.kz/rss/get_rates.cfm?fdate={day}.{month}.{year}"
    nbk_body = FIXTURE.read_text()
    freedom_url = "https://allratestoday.com/api/v1/bank-rates/kz/freedomkz"
    freedom_body = '{"rates": [{"code": "USD", "buy": "495", "sell": "505"}]}'

    async def _fetch(url_requested, _headers):
        if url_requested == nbk_url:
            return 200, nbk_body
        if url_requested == freedom_url:
            return 200, freedom_body
        raise AssertionError(f"unexpected url: {url_requested}")

    recent_nbk = (datetime.now(UTC) - timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S")
    conn: sqlite3.Connection = app.state.repo.conn
    conn.execute(
        "INSERT INTO fx_rates (rate_date, quote_currency, rate_per_usd, source, fetched_at)"
        " VALUES (?, 'EUR', 0.8, 'nbk', ?)",
        [today, recent_nbk],
    )
    app.state.config = Config(
        environment="local",
        dev_user_email="dev@local.test",
        allrates_api_key="test-key",
    )
    app.state.fx_fetch = _fetch

    refreshed = await client.post("/fx/refresh")
    assert refreshed.status_code == 200
    assert "Refreshed" in refreshed.headers["hx-trigger"]
    assert 'id="rail-fx-meta"' in refreshed.text
    assert 'hx-swap-oob="true"' in refreshed.text
    assert "freedomkz" in refreshed.text
    src = conn.execute(
        "SELECT source FROM fx_rates WHERE rate_date = ? AND quote_currency = 'KZT'",
        [today],
    ).fetchone()
    assert src is not None and src["source"] == "freedomkz"

    throttled = await client.post("/fx/refresh")
    assert throttled.status_code == 200
    assert "Rates refreshed recently" in throttled.headers["hx-trigger"]


pytestmark = pytest.mark.integration
