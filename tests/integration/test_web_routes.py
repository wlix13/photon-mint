from datetime import date

import pytest
from config import Config
from fastapi import FastAPI
from httpx import AsyncClient


async def test_health_returns_ok(client: AsyncClient):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_first_visit_provisions_user_workspace_and_seeds(client: AsyncClient, app: FastAPI):
    response = await client.get("/")
    assert response.status_code == 200
    assert "No cards yet" in response.text
    assert "Total Balance" in response.text

    conn = app.state.repo.conn
    user = conn.execute(
        "SELECT * FROM users WHERE email = ?",
        ("dev@local.test",),
    ).fetchone()
    assert user is not None
    assert user["display_currency"] == "USD"
    assert user["timezone"] == "UTC"

    workspace = conn.execute(
        "SELECT * FROM workspaces WHERE owner_user_id = ?", (user["id"],)
    ).fetchone()
    assert workspace is not None
    assert workspace["id"] == user["id"]
    assert workspace["name"] == "Personal"

    category_count = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
    tag_count = conn.execute("SELECT COUNT(*) FROM recurring_tags").fetchone()[0]
    card_count = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    assert category_count == 14
    assert tag_count == 4
    assert card_count == 0


async def test_second_visit_is_idempotent(client: AsyncClient, app: FastAPI):
    await client.get("/")
    conn = app.state.repo.conn
    first_counts = (
        conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM recurring_tags").fetchone()[0],
    )
    await client.get("/")
    second_counts = (
        conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM recurring_tags").fetchone()[0],
    )
    assert (
        first_counts
        == second_counts
        == (
            1,
            1,
            14,
            4,
        )
    )


async def test_dashboard_renders_cards_and_recent_activity(
    client: AsyncClient, provision_card: dict
):
    response = await client.get("/")
    assert response.status_code == 200
    assert "Freedom KZ" in response.text
    assert "Recent Activity" in response.text
    assert "2,500.50" in response.text


async def test_recurring_and_settings_pages_render(client: AsyncClient):
    recurring = await client.get("/recurring")
    assert recurring.status_code == 200
    assert "Normalized Monthly Burn" in recurring.text
    assert "Cash Needed Next 14 Days" in recurring.text
    assert "Add Recurring" in recurring.text
    settings = await client.get("/settings")
    assert settings.status_code == 200
    assert "Preferences" in settings.text
    assert 'value="USD" selected' in settings.text
    assert "Exchange Rates" in settings.text


async def test_unauthenticated_request_returns_401(app: FastAPI):
    app.state.config = Config(
        environment="production",
        dev_user_email=None,
    )
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://localhost",
    ) as ac:
        response = await ac.get("/")
    assert response.status_code == 401


async def test_access_header_identity_provisions_user(app: FastAPI):
    app.state.config = Config(
        environment="production",
        dev_user_email=None,
    )
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://localhost",
    ) as ac:
        response = await ac.get(
            "/", headers={"cf-access-authenticated-user-email": "user@example.com"}
        )
    assert response.status_code == 200
    conn = app.state.repo.conn
    row = conn.execute(
        "SELECT * FROM users WHERE email = ?",
        ("user@example.com",),
    ).fetchone()
    assert row is not None


async def test_local_mode_ignores_access_header(app: FastAPI):
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://localhost",
        headers={"cf-access-authenticated-user-email": "attacker@example.com"},
    ) as ac:
        response = await ac.get("/")
    assert response.status_code == 200
    conn = app.state.repo.conn
    attacker = conn.execute(
        "SELECT * FROM users WHERE email = ?",
        ("attacker@example.com",),
    ).fetchone()
    assert attacker is None
    dev = conn.execute(
        "SELECT * FROM users WHERE email = ?",
        ("dev@local.test",),
    ).fetchone()
    assert dev is not None


async def test_mutating_request_without_origin_is_rejected(app: FastAPI):
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://localhost",
    ) as ac:
        response = await ac.post("/cards", data={"name": "NoOrigin"})
    assert response.status_code == 403


async def test_mutating_request_with_foreign_origin_is_rejected(client: AsyncClient):
    response = await client.post(
        "/cards",
        data={"name": "EvilOrigin"},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403


async def test_currency_switch_updates_and_converts(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    conn = app.state.repo.conn
    await app.state.repo.upsert_fx_rates(
        [
            (
                "2026-12-12",
                "USD",
                1.0,
                "nbk",
            ),
            (
                "2026-12-12",
                "KZT",
                470.0,
                "nbk",
            ),
        ]
    )
    response = await client.post(
        "/preferences/currency",
        data={"currency": "KZT"},
    )
    assert response.status_code == 200
    assert "Display currency: KZT" in response.headers["hx-trigger"]
    row = conn.execute("SELECT display_currency FROM users").fetchone()
    assert row["display_currency"] == "KZT"
    assert 'id="hero"' in response.text
    assert "KZT" in response.text


async def test_dashboard_converts_totals_and_pockets(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    await app.state.repo.upsert_fx_rates(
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
                470.0,
                "nbk",
            ),
        ]
    )
    response = await client.get("/")
    assert response.status_code == 200
    assert "Total Balance" in response.text
    assert "105.32" in response.text


async def test_dashboard_missing_rate_renders_dash(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    response = await client.get("/")
    assert response.status_code == 200
    idx = response.text.find("hero-total")
    snippet = response.text[idx : idx + 400]
    assert "--" in snippet


async def test_include_in_total_zero_card_excluded_from_hero_total(
    client: AsyncClient, app: FastAPI
):
    await client.post(
        "/cards",
        data={
            "name": "Hidden",
            "institution": "",
            "color_hex": "#a78bfa",
            "include_in_total": "",
            "pocket_currency": ["USD"],
            "pocket_balance": ["999"],
        },
    )
    await client.post(
        "/cards",
        data={
            "name": "Counted",
            "institution": "",
            "color_hex": "#38bdf8",
            "include_in_total": "on",
            "pocket_currency": ["USD"],
            "pocket_balance": ["50"],
        },
    )
    response = await client.get("/")
    assert response.status_code == 200
    assert "Excluded from total" in response.text
    hero_start = response.text.find("hero-total")
    hero_snippet = response.text[hero_start : hero_start + 300]
    assert "50.00" in hero_snippet
    assert "999.00" not in hero_snippet


async def test_local_mode_allows_custom_route_host_and_blocks_cf_ray(app: FastAPI):
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://mint.wlix13.cloud",
    ) as ac:
        ok = await ac.get("/")
        assert ok.status_code == 200
        blocked = await ac.get("/", headers={"cf-ray": "9999999999999999-LAX"})
        assert blocked.status_code == 401
        post_ok = await ac.post(
            "/cards",
            data={"name": "LocalRoute"},
            headers={"origin": "http://localhost:8787"},
        )
        assert post_ok.status_code == 200
        post_evil = await ac.post(
            "/cards",
            data={"name": "EvilOrigin"},
            headers={"origin": "https://evil.example"},
        )
        assert post_evil.status_code == 403


async def test_require_same_origin_referer_null_and_forwarded_headers(app: FastAPI):
    from httpx import ASGITransport, AsyncClient

    app.state.config = Config(
        environment="production",
        dev_user_email=None,
    )
    transport = ASGITransport(app=app)
    headers_base = {"cf-access-authenticated-user-email": "user@example.com"}
    async with AsyncClient(transport=transport, base_url="http://internal.local") as ac:
        null_origin = await ac.post(
            "/cards",
            data={"name": "Null"},
            headers={**headers_base, "origin": "null"},
        )
        assert null_origin.status_code == 403
        malformed_origin = await ac.post(
            "/cards",
            data={"name": "Malformed"},
            headers={**headers_base, "origin": "http://[bad"},
        )
        assert malformed_origin.status_code == 403
        forged_fwd = await ac.post(
            "/cards",
            data={"name": "ForgedFwd"},
            headers={
                **headers_base,
                "referer": "https://app.example/settings",
                "x-forwarded-proto": "https",
                "x-forwarded-host": "app.example",
            },
        )
        assert forged_fwd.status_code == 403
        ref_ok = await ac.post(
            "/cards",
            data={"name": "RefOk"},
            headers={
                **headers_base,
                "referer": "http://internal.local/settings",
            },
        )
        assert ref_ok.status_code == 200
        ref_bad = await ac.post(
            "/cards",
            data={"name": "RefBad"},
            headers={
                **headers_base,
                "referer": "https://evil.example/settings",
            },
        )
        assert ref_bad.status_code == 403


async def test_malformed_hx_current_url_does_not_500(
    client: AsyncClient,
    provision_card: dict,
):
    usd = provision_card["pockets"]["USD"]
    tx_resp = await client.post(
        "/transactions",
        data={
            "kind": "expense",
            "pocket_id": usd,
            "amount": "5",
            "tx_date": "2026-12-12",
        },
        headers={"hx-current-url": "http://[bad"},
    )
    assert tx_resp.status_code == 200
    pref_resp = await client.post(
        "/preferences/currency",
        data={"currency": "KZT"},
        headers={"hx-current-url": "http://[bad"},
    )
    assert pref_resp.status_code == 200


async def test_security_headers_and_no_store_cache_control(client: AsyncClient):
    expected = {
        "cache-control": "private, no-store",
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "same-origin",
    }
    responses = [
        await client.get("/"),
        await client.get("/export/transactions.csv"),
        await client.get("/export/backup.json"),
        await client.delete("/transactions/does-not-exist"),
        await client.post(
            "/preferences",
            data={"display_currency": "USD", "timezone": "Mars/Olympus"},
        ),
    ]
    expected_statuses = [200, 200, 200, 404, 422]
    for resp, status in zip(responses, expected_statuses, strict=True):
        assert resp.status_code == status
        for name, value in expected.items():
            assert resp.headers.get(name) == value


async def test_currency_switch_swaps_oob_on_settings_path(
    client: AsyncClient,
    app: FastAPI,
):
    response = await client.post(
        "/preferences/currency",
        data={"currency": "KZT"},
        headers={"hx-current-url": "http://localhost/settings"},
    )
    assert response.status_code == 200
    assert response.headers.get("hx-refresh") is None
    for fragment_id in (
        "settings-preferences",
        "settings-fx",
        "rail-currencies",
        "mobile-ccy-select",
    ):
        assert f'id="{fragment_id}"' in response.text
    assert response.text.count('hx-swap-oob="true"') >= 4
    assert "Display currency: KZT" in response.headers["hx-trigger"]
    row = app.state.repo.conn.execute("SELECT display_currency FROM users").fetchone()
    assert row["display_currency"] == "KZT"


async def test_currency_switch_swaps_oob_on_transactions_and_recurring(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    tx_resp = await client.post(
        "/preferences/currency",
        data={"currency": "KZT"},
        headers={"hx-current-url": "http://localhost/transactions?month=2026-12"},
    )
    assert tx_resp.status_code == 200
    assert tx_resp.headers.get("hx-refresh") is None
    for fragment_id in ("tx-summary", "tx-rows", "rail-currencies", "mobile-ccy-select"):
        assert f'id="{fragment_id}"' in tx_resp.text
    assert tx_resp.text.count('hx-swap-oob="true"') >= 4

    rec_resp = await client.post(
        "/preferences/currency",
        data={"currency": "EUR"},
        headers={"hx-current-url": "http://localhost/recurring"},
    )
    assert rec_resp.status_code == 200
    assert rec_resp.headers.get("hx-refresh") is None
    for fragment_id in (
        "recurring-summary",
        "recurring-list",
        "rail-currencies",
        "mobile-ccy-select",
    ):
        assert f'id="{fragment_id}"' in rec_resp.text
    assert rec_resp.text.count('hx-swap-oob="true"') >= 4


async def test_mobile_currency_select_rendered_and_updated_oob(
    client: AsyncClient,
    provision_card: dict,
):
    await client.post(
        f"/cards/{provision_card['card_id']}/pockets",
        data={"currency": "GBP", "initial_balance": "10"},
    )
    page = await client.get("/")
    assert page.status_code == 200
    assert 'id="mobile-ccy-select"' in page.text
    idx = page.text.find('id="mobile-ccy-select"')
    select_html = page.text[idx : page.text.find("</select>", idx)]
    assert '<option value="GBP">' in select_html

    switched = await client.post(
        "/preferences/currency",
        data={"currency": "GBP"},
        headers={"hx-current-url": "http://localhost/"},
    )
    assert switched.status_code == 200
    idx = switched.text.find('id="mobile-ccy-select"')
    assert idx != -1
    oob_select = switched.text[idx : switched.text.find("</select>", idx)]
    assert 'hx-swap-oob="true"' in oob_select
    assert '<option value="GBP" selected>' in oob_select


async def test_collapsible_card_summaries_on_dashboard_and_fragment(
    client: AsyncClient,
    app: FastAPI,
    provision_card: dict,
):
    card_id = provision_card["card_id"]
    await client.post(
        f"/cards/{card_id}/pockets",
        data={"currency": "EUR", "initial_balance": "0"},
    )
    arch_resp = await client.post(
        f"/cards/{card_id}/pockets",
        data={"currency": "JPY", "initial_balance": "100"},
    )
    assert arch_resp.status_code == 200
    jpy_id = app.state.repo.conn.execute(
        "SELECT id FROM pockets WHERE card_id = ? AND currency = 'JPY'",
        [card_id],
    ).fetchone()["id"]
    await client.patch(f"/pockets/{jpy_id}", data={"archive": "1"})

    today = date.today().isoformat()
    await app.state.repo.upsert_fx_rates(
        [
            (today, "USD", 1.0, "nbk"),
            (today, "KZT", 500.0, "nbk"),
            (today, "EUR", 0.8, "nbk"),
        ]
    )
    page = await client.get("/")
    assert page.status_code == 200
    assert f'data-card-id="{card_id}"' in page.text
    assert "data-card-toggle" in page.text
    assert "data-cards-toggle-all" in page.text
    assert f'data-collapse-key="arch-pockets:{card_id}"' in page.text
    # 100 USD + 2500.50 KZT @ 500 (5.00 USD) + 0 EUR = 105.00 USD, 2 funded of 3 active
    assert "105.00" in page.text
    assert "2/3" in page.text

    # Switching to currency without FX rate marks card summary FX unavailable
    frag = await client.post(
        "/preferences/currency",
        data={"currency": "CHF"},
        headers={"hx-current-url": "http://localhost/"},
    )
    assert frag.status_code == 200
    assert f'data-card-id="{card_id}"' in frag.text
    assert "data-card-toggle" in frag.text
    assert "data-cards-toggle-all" in frag.text
    assert "FX unavailable" in frag.text


async def test_recurring_new_partial_zero_cards(client: AsyncClient):
    response = await client.get("/partials/recurring-new")
    assert response.status_code == 200
    assert "Add a card and currency pocket first" in response.text


async def test_full_html_emits_early_hints_link_and_htmx_omits_it(client: AsyncClient):
    from web.deps import APP_JS_VERSION, STYLES_VERSION

    full = await client.get("/")
    assert full.status_code == 200
    link = full.headers.get("link", "")
    assert f"</styles.css?v={STYLES_VERSION}>; rel=preload; as=style" in link
    assert "</htmx.min.js>; rel=preload; as=script" in link
    assert f"</app.js?v={APP_JS_VERSION}>; rel=preload; as=script" in link
    assert f'href="/styles.css?v={STYLES_VERSION}"' in full.text
    assert f'src="/app.js?v={APP_JS_VERSION}"' in full.text

    boosted = await client.get("/", headers={"hx-request": "true"})
    assert boosted.status_code == 200
    assert "link" not in boosted.headers


pytestmark = pytest.mark.integration
