import itertools
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from domain.errors import DuplicateCurrency, NotFound, PocketInUse
from domain.models import DomainValidationError
from infra.d1_repo import D1Repository
from infra.sqlite_repo import SqliteRepository

MIGRATION = Path(__file__).parent.parent.parent / "migrations" / "0001_init.sql"
TODAY = date.today().isoformat()


class RecordingConn:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self.log: list[tuple[str, tuple]] = []

    def execute(
        self,
        sql,
        params=None,
    ):
        self.log.append((sql, tuple(params or ())))
        if params is None:
            return self._conn.execute(sql)
        return self._conn.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __setattr__(
        self,
        name,
        value,
    ):
        if name in ("_conn", "log"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._conn, name, value)


class FakePrepared:
    def __init__(
        self,
        sql: str,
        d1: "FakeD1",
    ):
        self.sql = sql
        self.d1 = d1

    def bind(self, *params):
        self.d1.log.append((self.sql, tuple(params)))
        return self

    async def run(self):
        changes = 2 if "UNION ALL" in self.sql else 1
        return {"meta": {"changes": changes}}

    async def first(self):
        if self.d1.first_results:
            return self.d1.first_results.pop(0)
        return None

    async def all(self):
        return []


class FakeD1:
    def __init__(self, first_results: list[dict] | None = None):
        self.log: list[tuple[str, tuple]] = []
        self.first_results = list(first_results or [])
        self.batch_calls: list[int] = []

    def prepare(self, sql: str):
        return FakePrepared(sql, self)

    async def batch(self, statements):
        self.batch_calls.append(len(statements))
        return [{"results": [], "meta": {"changes": 1}} for _ in statements]


def fresh_conn():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(MIGRATION.read_text())
    return conn


CONTROL = {
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
}


def normalize(log, drop_transaction_control=True):
    if not drop_transaction_control:
        return list(log)
    return [entry for entry in log if entry[0].strip().upper() not in CONTROL]


@pytest.fixture
async def two_worlds():
    repo = SqliteRepository(fresh_conn())
    user_a, ws_a = await repo.provision_user("a@local.test")
    user_b, ws_b = await repo.provision_user("b@local.test")
    card_a = await repo.create_card(
        ws_a.id,
        "Card A",
        "",
        "#38bdf8",
        True,
        [("KZT", 100_00)],
    )
    return repo, (user_a, ws_a, card_a), (user_b, ws_b)


async def test_workspace_isolation_on_reads(two_worlds):
    repo, (_ua, _ws_a, card_a), (_ub, ws_b) = two_worlds
    pocket_a = card_a.pockets[0]
    assert await repo.get_pocket(pocket_a.id, ws_b.id) is None
    cards_b = await repo.list_cards_with_pockets(ws_b.id)
    assert cards_b == []


async def test_pocketless_card_visible_and_pocketable(two_worlds):
    repo, (_ua, ws_a, _card_a), (_ub, ws_b) = two_worlds
    empty = await repo.create_card(
        ws_a.id,
        "Bare",
        "",
        "#38bdf8",
        True,
        [],
    )
    cards = {c.name: c for c in await repo.list_cards_with_pockets(ws_a.id)}
    assert cards["Bare"].pockets == []
    assert [c.name for c in await repo.list_cards_with_pockets(ws_b.id)] == []
    await repo.add_pocket(
        empty.id,
        ws_a.id,
        "EUR",
        0,
    )
    cards = {c.name: c for c in await repo.list_cards_with_pockets(ws_a.id)}
    assert [p.currency for p in cards["Bare"].pockets] == ["EUR"]


async def test_workspace_isolation_on_writes(two_worlds):
    repo, (user_a, ws_a, card_a), (user_b, ws_b) = two_worlds
    pocket_a = card_a.pockets[0]
    with pytest.raises(NotFound):
        await repo.create_expense(
            ws_b.id, user_b.id, pocket_a.id, 10_00, None, None, TODAY, "steal", None
        )
    with pytest.raises(NotFound):
        await repo.reconcile_pocket(
            pocket_a.id,
            ws_b.id,
            user_b.id,
            5_00,
            TODAY,
            "",
        )
    with pytest.raises(NotFound):
        await repo.edit_transaction(
            "nope",
            ws_b.id,
            5_00,
            pocket_a.id,
            TODAY,
            None,
            "x",
        )


async def test_duplicate_currency_on_add_pocket(two_worlds):
    repo, (_ua, ws_a, card_a), _b = two_worlds
    with pytest.raises(DuplicateCurrency):
        await repo.add_pocket(
            card_a.id,
            ws_a.id,
            "KZT",
            0,
        )


async def test_archive_pocket_blocked_by_active_recurring_item(two_worlds):
    repo, (_ua, ws_a, card_a), _b = two_worlds
    pocket = card_a.pockets[0]
    repo.conn.execute(
        "INSERT INTO recurring_items (id, workspace_id, pocket_id, name, billing_amount_minor,"
        " billing_currency, interval_unit, next_due_date)"
        " VALUES ('r1', ?, ?, 'Hetzner', 5_49, 'EUR', 'month', '2027-01-01')",
        [ws_a.id, pocket.id],
    )
    with pytest.raises(PocketInUse) as e:
        await repo.archive_pocket(pocket.id, ws_a.id, True)
    assert "Hetzner" in str(e.value)
    row = repo.conn.execute(
        "SELECT is_archived FROM pockets WHERE id = ?",
        [pocket.id],
    ).fetchone()
    assert row["is_archived"] == 0


async def test_unarchive_pocket_not_blocked_by_recurring_item(two_worlds):
    repo, (_ua, ws_a, card_a), _b = two_worlds
    pocket = card_a.pockets[0]
    repo.conn.execute(
        "INSERT INTO recurring_items (id, workspace_id, pocket_id, name, billing_amount_minor,"
        " billing_currency, interval_unit, next_due_date)"
        " VALUES ('r1', ?, ?, 'Hetzner', 5_49, 'EUR', 'month', '2027-01-01')",
        [ws_a.id, pocket.id],
    )
    repo.conn.execute(
        "UPDATE pockets SET is_archived = 1 WHERE id = ?",
        [pocket.id],
    )
    await repo.archive_pocket(pocket.id, ws_a.id, False)
    row = repo.conn.execute(
        "SELECT is_archived FROM pockets WHERE id = ?",
        [pocket.id],
    ).fetchone()
    assert row["is_archived"] == 0


def make_id_factory():
    counter = itertools.count()

    def factory():
        return f"id-{next(counter)}"

    return factory


def make_repos(first_results=None):
    sqlite_conn = RecordingConn(fresh_conn())
    sqlite_repo = SqliteRepository(
        sqlite_conn, id_factory=make_id_factory(), token_factory=lambda: "tok"
    )
    d1 = FakeD1(first_results)
    d1_repo = D1Repository(
        d1,
        id_factory=make_id_factory(),
        token_factory=lambda: "tok",
    )
    return sqlite_conn, sqlite_repo, d1, d1_repo


async def test_golden_sequence_provision_user():
    sqlite_conn, sqlite_repo, d1, d1_repo = make_repos(
        first_results=[
            {
                "id": "id-0",
                "email": "dev@local.test",
                "display_currency": "USD",
                "timezone": "UTC",
            },
            {
                "id": "id-0",
                "name": "Personal",
                "owner_user_id": "id-0",
                "inbox_token": "tok",
            },
        ]
    )
    await sqlite_repo.provision_user("dev@local.test")
    await d1_repo.provision_user("dev@local.test")
    # PRAGMA foreign_keys = ON runs in SqliteRepository.__init__ before queries.
    sqlite_log = [
        entry for entry in normalize(sqlite_conn.log) if not entry[0].startswith("PRAGMA")
    ]
    assert sqlite_log == normalize(d1.log)
    assert len(sqlite_log) > 0


async def test_golden_sequence_create_expense():
    pocket_row = {
        "id": "id-20",
        "card_id": "id-19",
        "currency": "KZT",
        "opening_balance_minor": 100_00,
        "is_archived": 0,
        "card_name": "Freedom KZ",
        "card_institution": "",
        "color_hex": "#38bdf8",
        "include_in_total": 1,
        "sort_order": 0,
        "card_is_archived": 0,
        "workspace_id": "id-0",
        "balance_minor": 100_00,
    }
    sqlite_conn, sqlite_repo, d1, d1_repo = make_repos(
        first_results=[
            {
                "id": "id-0",
                "email": "dev@local.test",
                "display_currency": "USD",
                "timezone": "UTC",
            },
            {
                "id": "id-0",
                "name": "Personal",
                "owner_user_id": "id-0",
                "inbox_token": "tok",
            },
            pocket_row,
        ]
    )
    await sqlite_repo.provision_user("dev@local.test")
    await d1_repo.provision_user("dev@local.test")
    card_sqlite = await sqlite_repo.create_card(
        "id-0", "Freedom KZ", "", "#38bdf8", True, [("KZT", 100_00)]
    )
    await d1_repo.create_card(
        "id-0",
        "Freedom KZ",
        "",
        "#38bdf8",
        True,
        [("KZT", 100_00)],
    )
    assert card_sqlite.pockets[0].id == "id-20"

    sqlite_conn.log.clear()
    d1.log.clear()
    await sqlite_repo.create_expense(
        "id-0", "id-0", "id-20", 10_00, None, None, TODAY, "coffee", None
    )
    await d1_repo.create_expense(
        "id-0",
        "id-0",
        "id-20",
        10_00,
        None,
        None,
        TODAY,
        "coffee",
        None,
    )
    assert normalize(sqlite_conn.log) == normalize(d1.log)
    assert len(normalize(sqlite_conn.log)) > 0


async def test_golden_sequence_create_transfer():
    def pocket_row(
        pocket_id,
        card_id,
        currency,
        opening,
        card_name,
        color,
    ):
        return {
            "id": pocket_id,
            "card_id": card_id,
            "currency": currency,
            "opening_balance_minor": opening,
            "is_archived": 0,
            "card_name": card_name,
            "card_institution": "",
            "color_hex": color,
            "include_in_total": 1,
            "sort_order": 0,
            "card_is_archived": 0,
            "workspace_id": "id-0",
            "balance_minor": opening,
        }

    sqlite_conn, sqlite_repo, d1, d1_repo = make_repos(
        first_results=[
            {
                "id": "id-0",
                "email": "dev@local.test",
                "display_currency": "USD",
                "timezone": "UTC",
            },
            {
                "id": "id-0",
                "name": "Personal",
                "owner_user_id": "id-0",
                "inbox_token": "tok",
            },
            pocket_row(
                "id-20",
                "id-19",
                "RUB",
                100_00,
                "Card A",
                "#38bdf8",
            ),
            pocket_row(
                "id-22",
                "id-21",
                "KZT",
                0,
                "Card B",
                "#a78bfa",
            ),
        ]
    )
    await sqlite_repo.provision_user("dev@local.test")
    await d1_repo.provision_user("dev@local.test")
    source_sqlite = await sqlite_repo.create_card(
        "id-0", "Card A", "", "#38bdf8", True, [("RUB", 100_00)]
    )
    dest_sqlite = await sqlite_repo.create_card(
        "id-0",
        "Card B",
        "",
        "#a78bfa",
        True,
        [("KZT", 0)],
    )
    await d1_repo.create_card(
        "id-0",
        "Card A",
        "",
        "#38bdf8",
        True,
        [("RUB", 100_00)],
    )
    await d1_repo.create_card(
        "id-0",
        "Card B",
        "",
        "#a78bfa",
        True,
        [("KZT", 0)],
    )
    assert source_sqlite.pockets[0].id == "id-20"
    assert dest_sqlite.pockets[0].id == "id-22"

    sqlite_conn.log.clear()
    d1.log.clear()
    await sqlite_repo.create_transfer(
        "id-0", "id-0", "id-20", "id-22", 40_00, 260_00, TODAY, "convert"
    )
    await d1_repo.create_transfer(
        "id-0",
        "id-0",
        "id-20",
        "id-22",
        40_00,
        260_00,
        TODAY,
        "convert",
    )
    assert normalize(sqlite_conn.log) == normalize(d1.log)
    assert len(normalize(sqlite_conn.log)) > 0


async def test_cross_workspace_update_recurring_preserves_foreign_tags():
    conn = sqlite3.connect(":memory:")
    conn.executescript(MIGRATION.read_text())
    repo = SqliteRepository(conn)
    _u1, ws1 = await repo.provision_user("a@local.test")
    _u2, ws2 = await repo.provision_user("b@local.test")
    c1 = await repo.create_card(ws1.id, "A", "", "#38bdf8", True, [("USD", 100_00)])
    tags1 = await repo.list_tags(ws1.id)
    item_id = await repo.create_recurring_item(
        ws1.id,
        c1.pockets[0].id,
        None,
        "WS1 Item",
        10_00,
        "USD",
        "month",
        1,
        TODAY,
        False,
        "{}",
        [tags1[0]["id"]],
    )
    await repo.update_recurring_item(
        item_id,
        ws2.id,
        c1.pockets[0].id,
        None,
        "Hijacked",
        10_00,
        "USD",
        "month",
        1,
        TODAY,
        False,
        True,
        "{}",
        [],
    )
    items = await repo.list_recurring_items(ws1.id)
    assert items[0].name == "WS1 Item"
    assert [t["id"] for t in items[0].tags] == [tags1[0]["id"]]


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("load_dashboard_snapshot", ("ws-1", "2026-12-01", "2026-12-31")),
        ("load_transactions_snapshot", ("ws-1", "2026-12-01", "2026-12-31")),
        ("load_recurring_snapshot", ("ws-1", None)),
        ("load_recurring_snapshot", ("ws-1", "tag-1")),
        ("load_settings_snapshot", ("ws-1",)),
        ("load_quick_add_snapshot", ("ws-1",)),
    ],
)
async def test_d1_snapshots_use_single_batch_and_match_sqlite_parity(method, args):
    sqlite_conn, sqlite_repo, d1, d1_repo = make_repos()
    sqlite_conn.log.clear()
    await getattr(sqlite_repo, method)(*args)
    await getattr(d1_repo, method)(*args)
    assert len(d1.batch_calls) == 1
    assert d1.batch_calls[0] == len(normalize(d1.log))
    assert normalize(sqlite_conn.log) == normalize(d1.log)


async def test_delete_category_contracts(two_worlds):
    repo, (_ua, ws_a, card_a), (_ub, ws_b) = two_worlds
    pocket_a = card_a.pockets[0]

    # Unused archived category deletes and frees name
    await repo.create_category(ws_a.id, "Temp", "expense")
    cat_temp = repo.conn.execute(
        "SELECT id FROM categories WHERE workspace_id = ? AND name = 'Temp'", [ws_a.id]
    ).fetchone()["id"]
    # Active (unarchived) category rejected
    with pytest.raises(DomainValidationError):
        await repo.delete_category(cat_temp, ws_a.id)
    assert repo.conn.execute("SELECT id FROM categories WHERE id = ?", [cat_temp]).fetchone()

    await repo.update_category(cat_temp, ws_a.id, "Temp", "expense", True)
    # Cross-workspace delete rejected
    with pytest.raises(NotFound):
        await repo.delete_category(cat_temp, ws_b.id)
    assert repo.conn.execute("SELECT id FROM categories WHERE id = ?", [cat_temp]).fetchone()

    await repo.delete_category(cat_temp, ws_a.id)
    row = repo.conn.execute("SELECT id FROM categories WHERE id = ?", [cat_temp]).fetchone()
    assert row is None
    await repo.create_category(ws_a.id, "Temp", "expense")

    # Archived category referenced by pending transaction rejected
    await repo.create_category(ws_a.id, "PendingCat", "expense")
    cat_pending = repo.conn.execute(
        "SELECT id FROM categories WHERE workspace_id = ? AND name = 'PendingCat'", [ws_a.id]
    ).fetchone()["id"]
    await repo.update_category(cat_pending, ws_a.id, "PendingCat", "expense", True)
    repo.conn.execute(
        "INSERT INTO transactions (id, workspace_id, pocket_id, category_id, kind, amount_minor,"
        " currency, tx_date, status, source, created_by_user_id)"
        " VALUES ('tx-p', ?, ?, ?, 'expense', 500, 'KZT', ?, 'pending', 'web', ?)",
        [ws_a.id, pocket_a.id, cat_pending, TODAY, _ua.id],
    )
    with pytest.raises(DomainValidationError):
        await repo.delete_category(cat_pending, ws_a.id)
    assert repo.conn.execute("SELECT id FROM categories WHERE id = ?", [cat_pending]).fetchone()

    # Archived category referenced by inactive recurring item rejected
    await repo.create_category(ws_a.id, "RecCat", "expense")
    cat_rec = repo.conn.execute(
        "SELECT id FROM categories WHERE workspace_id = ? AND name = 'RecCat'", [ws_a.id]
    ).fetchone()["id"]
    await repo.update_category(cat_rec, ws_a.id, "RecCat", "expense", True)
    repo.conn.execute(
        "INSERT INTO recurring_items (id, workspace_id, pocket_id, category_id, name,"
        " billing_amount_minor, billing_currency, interval_unit, next_due_date, is_active)"
        " VALUES ('rec-i', ?, ?, ?, 'OldSub', 500, 'KZT', 'month', ?, 0)",
        [ws_a.id, pocket_a.id, cat_rec, TODAY],
    )
    with pytest.raises(DomainValidationError):
        await repo.delete_category(cat_rec, ws_a.id)
    assert repo.conn.execute("SELECT id FROM categories WHERE id = ?", [cat_rec]).fetchone()


async def test_provision_user_recovers_missing_workspace():
    sqlite_repo = SqliteRepository(fresh_conn())
    sqlite_repo.conn.execute(
        "INSERT INTO users (id, email, display_currency, timezone)"
        " VALUES ('u-orphan', 'orphan@local.test', 'USD', 'UTC')"
    )
    assert await sqlite_repo.get_workspace_by_owner("u-orphan") is None

    recovered_user, recovered_ws = await sqlite_repo.provision_user("orphan@local.test")
    assert recovered_user.id == "u-orphan"
    assert recovered_ws.id == "u-orphan"
    assert len(await sqlite_repo.list_categories(recovered_ws.id)) > 0
    assert len(await sqlite_repo.list_tags(recovered_ws.id)) > 0

    class OrphanUserD1(FakeD1):
        async def batch(self, statements):
            self.batch_calls.append(len(statements))
            if len(self.batch_calls) == 1:
                raise RuntimeError("UNIQUE constraint failed: users.email")
            return [{"results": [], "meta": {"changes": 1}} for _ in statements]

    d1 = OrphanUserD1(
        first_results=[
            {
                "id": "u-1",
                "email": "orphan@local.test",
                "display_currency": "USD",
                "timezone": "UTC",
            },
            None,
            {
                "id": "u-1",
                "name": "Personal",
                "owner_user_id": "u-1",
                "inbox_token": "tok-2",
            },
        ]
    )
    d1_repo = D1Repository(d1, id_factory=make_id_factory(), token_factory=lambda: "tok-2")
    d1_user, d1_ws = await d1_repo.provision_user("orphan@local.test")
    assert d1_user.id == "u-1"
    assert d1_ws.id == "u-1"
    assert len(d1.batch_calls) == 2
    assert any("INTO workspaces" in sql for sql, _ in d1.log)


pytestmark = pytest.mark.integration
