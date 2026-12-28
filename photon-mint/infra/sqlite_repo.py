import sqlite3

from infra import statements as stmt
from infra.base_repo import BaseSqlRepository


class SqliteRepository(BaseSqlRepository):
    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        id_factory=None,
        token_factory=None,
    ) -> None:
        super().__init__(id_factory=id_factory, token_factory=token_factory)
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.conn.isolation_level = None
        self.conn.execute("PRAGMA foreign_keys = ON")

    async def _run(
        self,
        sql: str,
        params: list,
    ) -> int:
        return self.conn.execute(sql, params).rowcount

    async def _batch(self, statements: list[tuple[str, list]]) -> list[int]:
        self.conn.execute("BEGIN")
        try:
            counts = [self.conn.execute(sql, params).rowcount for sql, params in statements]
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        return counts

    async def _batch_read(self, statements: list[tuple[str, list]]) -> list[list[dict]]:
        return [
            [dict(row) for row in self.conn.execute(sql, params).fetchall()]
            for sql, params in statements
        ]

    async def _first(
        self,
        sql: str,
        params: list,
    ) -> dict | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    async def _all(
        self,
        sql: str,
        params: list,
    ) -> list[dict]:
        return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    def _is_unique_violation(self, exc: Exception) -> bool:
        return isinstance(exc, sqlite3.IntegrityError) and "UNIQUE" in str(exc)

    def _is_provisioning_constraint_error(self, exc: Exception) -> bool:
        return isinstance(exc, sqlite3.IntegrityError)

    async def health(self) -> bool:
        self.conn.execute(stmt.HEALTH)
        return True
