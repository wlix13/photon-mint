---
name: python-workers-d1
description: Cloudflare Python Workers and D1 conventions for photon-mint.
---

# Python Workers + D1 (`photon-mint`)

Use installed `workers-py` / `pywrangler` and project conventions in
`wrangler.example.jsonc` and `scripts/render_wrangler.py`.

## Runtime Model

- Python Workers run on Pyodide inside V8 isolates
  (`compatibility_flags = ["python_workers"]`; `compatibility_date >= 2026-09-08`
  selects Python 3.14, `2025-09-29`..`2026-09-07` selects Python 3.13).
- Entrypoint `Default(WorkerEntrypoint)` accesses bindings on `self.env` and
  execution context on `self.ctx`.
- `workers.asgi.fetch(app, request, self.env, self.ctx)` forwards HTTP
  requests into FastAPI.
- `tzdata` is required for `zoneinfo.ZoneInfo(...)` because Pyodide ships no
  system timezone database.
- Keep `photon-mint/domain/` pure stdlib + `pydantic` (zero imports from
  `workers`, `js`, `pyodide`, `fastapi`, or `infra`).
- `uv run poe serve:dev` runs `pywrangler dev`; `uv run poe db:migrate:dev`
  applies local D1 migrations.

## Per-Request Binding Rule

- NEVER cache `env.DB` or `D1Repository(env.DB)` on module globals or
  `app.state`.
- Read `request.scope["env"].DB` and construct a fresh `D1Repository` per
  request (allow pre-injected `app.state.repo` only for test harnesses).
- Same rule for secrets/config: construct `Config.from_env(request.scope["env"])`
  per request.
- Keep `ENVIRONMENT == "local"` dev-email fallback fail-closed when `cf-ray`
  is present (real edge traffic), while allowing `pywrangler dev` custom-domain
  route hosts locally.

## D1 Batch Atomicity Gotcha

- In `env.DB.batch([...])`, a guarded `INSERT`, `UPDATE`, or `DELETE` that
  affects 0 rows does NOT abort the rest of the batch.
- Every dependent statement in a batch must carry its own guard
  (`EXISTS (...)` / `WHERE ...`) or run in a second step conditioned on the
  first statement's change count.
- Never bundle `update_recurring_due` into the same batch as a guarded
  auto-confirm insert when a 0-row result falls back to creating a pending row.
- For `UNION ALL` multi-leg inserts (such as transfers), repeat the FULL
  combined guard (both source and destination pocket checks, workspace scope,
  active flags, non-negative balance) in every `UNION ALL` branch so 0 or 2
  rows insert, never 1 orphan row.
- Scope child-table mutations (such as `recurring_item_tags`) with
  `workspace_id` subqueries so direct repository calls cannot mutate another
  workspace's rows.

## D1 vs `sqlite3` Parity

- Always run `PRAGMA foreign_keys = ON` on `SqliteRepository` connections
  (`migrations/0001_init.sql` only applies to the migration connection, while
  D1 enforces FKs by default).
- Bind Python `None` as SQL `NULL`.
- Unwrap D1 `JsDict` rows into plain dicts or Pydantic models inside
  `d1_repo.py` so runtime proxy objects never leak into `domain/` or Jinja2.
- Share one SQL source (`photon-mint/infra/statements/`) between `d1_repo.py`
  and `sqlite_repo.py`, keeping method behavior and exception types identical.
- Detect unique constraint violations consistently in both repos and map them
  to domain errors (`DuplicateCurrency`, `DomainValidationError`) instead of
  leaking raw 500s.

## Entrypoint, Config & Observability

- Edit `wrangler.example.jsonc`, never the gitignored `wrangler.jsonc`, and
  validate via `uv run poe wrangler:render:check`.
- Keep `compatibility_date` current and review runtime changes when bumping.
- Enable both `observability.logs` and `observability.traces`
  (`head_sampling_rate`).
- Emit structured JSON logs (`print(json.dumps({"event": ..., ...}))`) in
  cron/handlers, never unstructured string concatenation.
- Static asset passthrough in `entry.py` checks `method in ("GET", "HEAD")` and
  normalizes decoded paths (`posixpath.normpath(unquote(path))`) to block
  traversal.
- Never run `wrangler deploy` / `pywrangler deploy`, remote D1 migrations,
  `secret put`, or `git push` without explicit user confirmation; hand the
  user exact commands instead.
