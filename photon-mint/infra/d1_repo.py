from infra import statements as stmt
from infra.base_repo import BaseSqlRepository


def _changes(result) -> int:
    if result is None:
        return 0
    meta = result["meta"] if isinstance(result, dict) else getattr(result, "meta", None)
    if isinstance(meta, dict):
        return int(meta["changes"])
    return int(getattr(meta, "changes", 0))


def _rows(result) -> list[dict]:
    if result is None:
        return []
    if isinstance(result, dict):
        rows = result.get("results", [])
    elif isinstance(result, list):
        rows = result
    else:
        rows = getattr(result, "results", [])
    return [dict(row) for row in rows] if rows is not None else []


class D1Repository(BaseSqlRepository):
    # env.DB JS binding proxy, JS objects never leave module

    def __init__(
        self,
        db: object,
        *,
        id_factory=None,
        token_factory=None,
    ) -> None:
        super().__init__(id_factory=id_factory, token_factory=token_factory)
        self.db = db

    async def _run(
        self,
        sql: str,
        params: list,
    ) -> int:
        result = await self.db.prepare(sql).bind(*params).run()
        return _changes(result)

    async def _batch(self, statements: list[tuple[str, list]]) -> list[int]:
        prepared = [self.db.prepare(sql).bind(*params) for sql, params in statements]
        results = await self.db.batch(prepared)
        return [_changes(result) for result in results]

    async def _batch_read(self, statements: list[tuple[str, list]]) -> list[list[dict]]:
        prepared = [self.db.prepare(sql).bind(*params) for sql, params in statements]
        results = await self.db.batch(prepared)
        return [_rows(result) for result in results]

    async def _first(
        self,
        sql: str,
        params: list,
    ) -> dict | None:
        row = await self.db.prepare(sql).bind(*params).first()
        return dict(row) if row is not None else None

    async def _all(
        self,
        sql: str,
        params: list,
    ) -> list[dict]:
        result = await self.db.prepare(sql).bind(*params).all()
        # JS D1 .all() returns {"results": [...]}, tests return plain list
        if isinstance(result, dict):
            result = result["results"]
        return [dict(row) for row in result]

    def _is_unique_violation(self, exc: Exception) -> bool:
        return "UNIQUE" in str(exc)

    def _is_provisioning_constraint_error(self, exc: Exception) -> bool:
        msg = str(exc)
        return "UNIQUE" in msg or "FOREIGN KEY" in msg or "constraint" in msg.lower()

    async def health(self) -> bool:
        await self.db.prepare(stmt.HEALTH).first()
        return True
