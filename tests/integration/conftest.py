import sqlite3
from pathlib import Path

import pytest
from app import create_app
from config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from infra.sqlite_repo import SqliteRepository

MIGRATION = Path(__file__).parent.parent.parent / "migrations" / "0001_init.sql"


@pytest.fixture
def app() -> FastAPI:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(MIGRATION.read_text())
    application = create_app()
    application.state.repo = SqliteRepository(conn)
    application.state.config = Config(
        environment="local",
        dev_user_email="dev@local.test",
    )
    return application


@pytest.fixture
async def client(app: FastAPI):
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://localhost",
        headers={"origin": "http://localhost"},
    ) as ac:
        yield ac


@pytest.fixture
async def provision_card(client: AsyncClient, app: FastAPI) -> dict:
    response = await client.post(
        "/cards",
        data={
            "name": "Freedom KZ",
            "institution": "Freedom Bank",
            "color_hex": "#38bdf8",
            "include_in_total": "on",
            "pocket_currency": ["USD", "KZT"],
            "pocket_balance": ["100.00", "2500.50"],
        },
    )
    assert response.status_code == 200
    conn: sqlite3.Connection = app.state.repo.conn
    card_id = conn.execute(
        "SELECT id FROM cards WHERE name = ?",
        ("Freedom KZ",),
    ).fetchone()["id"]
    rows = conn.execute(
        "SELECT id, currency FROM pockets WHERE card_id = ?",
        (card_id,),
    ).fetchall()
    return {"card_id": card_id, "pockets": {row["currency"]: row["id"] for row in rows}}


@pytest.fixture
def balance(app: FastAPI):
    conn: sqlite3.Connection = app.state.repo.conn

    def _balance(pocket_id: str) -> int:
        row = conn.execute(
            "SELECT opening_balance_minor + COALESCE(("
            "SELECT SUM(CASE kind WHEN 'income' THEN amount_minor"
            " WHEN 'transfer_in' THEN amount_minor"
            " WHEN 'expense' THEN -amount_minor"
            " WHEN 'transfer_out' THEN -amount_minor"
            " WHEN 'adjustment' THEN amount_minor END)"
            " FROM transactions WHERE pocket_id = ? AND status = 'confirmed'), 0) AS balance"
            " FROM pockets WHERE id = ?",
            (pocket_id, pocket_id),
        ).fetchone()
        return row["balance"]

    return _balance
