import asyncio
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from domain.currency import convert_minor
from domain.models import format_minor
from domain.recurring import MAX_CRON_ITERATIONS, advance_due_date

from infra import statements as stmt
from infra.fx_providers import AllRatesTodayProvider, FxProviderError, NbkXmlProvider
from infra.fx_table import FxRateTable
from infra.notifier import NotificationEvent

FX_FETCH_TIMEOUT_S = 10
FX_BODY_MAX_CHARS = 1_000_000
DUE_ITEMS_PER_WORKSPACE_CAP = 100


def _log_json(event: str, **fields: object) -> None:
    print(json.dumps({"event": event, **fields}, ensure_ascii=True))


def _is_unique_violation(e: Exception) -> bool:
    return "UNIQUE" in str(e)


async def _process_item(
    repo,
    table,
    row: dict,
    ws_today: date,
    stats: dict,
) -> None:
    due = date.fromisoformat(row["next_due_date"])
    iterations = 0
    while due <= ws_today and iterations < MAX_CRON_ITERATIONS:
        iterations += 1
        new_due = advance_due_date(
            due,
            row["interval_unit"],
            row["interval_count"],
        )
        try:
            if row["auto_confirm"]:
                await _auto_confirm_occurrence(
                    repo,
                    row,
                    due,
                    new_due,
                    stats,
                )
            else:
                await _prompt_occurrence(
                    repo,
                    table,
                    row,
                    due,
                    new_due,
                    stats,
                )
        except Exception as e:
            if _is_unique_violation(e):
                await repo.update_recurring_due(
                    row["id"],
                    row["workspace_id"],
                    new_due.isoformat(),
                )
                stats["replayed"] += 1
            else:
                raise
        due = new_due


async def _auto_confirm_occurrence(
    repo,
    row,
    due,
    new_due,
    stats,
) -> None:
    due_iso = due.isoformat()
    new_due_iso = new_due.isoformat()
    inserted = await repo.run_batch(
        [
            stmt.insert_recurring_expense(
                repo.new_id(),
                row["id"],
                row["workspace_id"],
                row["category_id"],
                row["billing_amount_minor"],
                None,
                None,
                due_iso,
                row["name"],
            )
        ]
    )
    if inserted[0] == 1:
        await repo.update_recurring_due(
            row["id"],
            row["workspace_id"],
            new_due_iso,
        )
        stats["auto_confirmed"] += 1
        return
    pending = [
        stmt.insert_recurring_pending_expense(
            repo.new_id(),
            row["id"],
            row["workspace_id"],
            row["category_id"],
            row["billing_amount_minor"],
            None,
            None,
            due_iso,
            row["name"] + " (insufficient balance for auto-confirm)",
        ),
        stmt.update_recurring_due_if_recorded(
            row["id"],
            row["workspace_id"],
            due_iso,
            new_due_iso,
        ),
    ]
    counts = await repo.run_batch(pending)
    if counts[0] == 1:
        stats["degraded"] += 1


async def _prompt_occurrence(
    repo,
    table,
    row,
    due,
    new_due,
    stats,
) -> None:
    same_currency = row["billing_currency"] == row["pocket_currency"]
    prefill = row["billing_amount_minor"] if same_currency else 0
    original_amount = None
    original_currency = None
    if not same_currency and row["billing_amount_minor"] > 0:
        original_amount = row["billing_amount_minor"]
        original_currency = row["billing_currency"]
        result = await convert_minor(
            row["billing_amount_minor"],
            row["billing_currency"],
            row["pocket_currency"],
            due,
            table,
        )
        if not result.is_unavailable and result.amount_minor is not None:
            prefill = result.amount_minor
    statements = [
        stmt.insert_recurring_pending_expense(
            repo.new_id(),
            row["id"],
            row["workspace_id"],
            row["category_id"],
            prefill,
            original_amount,
            original_currency,
            due.isoformat(),
            row["name"],
        ),
        stmt.update_recurring_due_if_recorded(
            row["id"],
            row["workspace_id"],
            due.isoformat(),
            new_due.isoformat(),
        ),
    ]
    counts = await repo.run_batch(statements)
    if counts[0] == 1:
        stats["pending_created"] += 1


FX_USER_AGENT = "Mozilla/5.0 (compatible; finance-ledger/1.0)"


def fx_request_headers(headers: dict[str, str]) -> dict[str, str]:
    """Attach User-Agent required by NBK."""

    return {**headers, "user-agent": FX_USER_AGENT}


def worker_fetch_text():
    # Worker runtime fetch adapter, importable only inside Cloudflare Workers
    from workers import fetch

    async def _fetch(url: str, headers: dict[str, str]) -> tuple[int, str]:
        response = await fetch(
            url,
            method="GET",
            headers=fx_request_headers(headers),
        )
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                parsed_length = int(content_length)
            except ValueError:
                raise FxProviderError(f"invalid content-length: {content_length}") from None
            if parsed_length > FX_BODY_MAX_CHARS:
                raise FxProviderError(f"fx response too large: {content_length} bytes")
        body = await response.text()
        if len(body) > FX_BODY_MAX_CHARS:
            raise FxProviderError("fx response body exceeds size cap")
        return int(response.status), body

    return _fetch


async def ingest_fx_rates(
    repo,
    today: date,
    fetch_text,
    api_key: str | None,
) -> int:
    """Ingest daily FX rates with freedomkz primary and NBK gap-fill."""

    rates: dict[str, float] = {}
    sources: dict[str, str] = {}
    if api_key:
        try:
            primary = await asyncio.wait_for(
                AllRatesTodayProvider(fetch_text, api_key).fetch_rates(today),
                timeout=FX_FETCH_TIMEOUT_S,
            )
            rates.update(primary)
            sources.update({code: "freedomkz" for code in primary})
        except Exception as e:
            _log_json("cron_fx_error", provider="freedomkz", error=str(e))
    try:
        nbk = await asyncio.wait_for(
            NbkXmlProvider(fetch_text).fetch_rates(today),
            timeout=FX_FETCH_TIMEOUT_S,
        )
        for code, rate in nbk.items():
            if code not in rates:
                rates[code] = rate
                sources[code] = "nbk"
    except Exception as e:
        _log_json("cron_fx_error", provider="nbk", error=str(e))
    if not rates:
        return 0
    await repo.upsert_fx_rates(
        [
            (
                today.isoformat(),
                code,
                rate,
                sources.get(code, "nbk"),
            )
            for code, rate in rates.items()
        ]
    )
    return len(rates)


def default_fx_fetch():
    """Return worker fetch adapter or None outside Workers runtime."""

    try:
        return worker_fetch_text()
    except Exception:
        return None


async def prefetch_missing_rates(
    repo,
    dates,
    fetch_text=None,
) -> bool:
    """Fetch missing NBK historical rates once per date, swallow failures."""

    fetcher = fetch_text or default_fx_fetch()
    if fetcher is None:
        return False
    inserted = False
    for day in sorted(set(dates)):
        try:
            if await repo.has_fx_rates(day.isoformat()):
                continue
            rates = await asyncio.wait_for(
                NbkXmlProvider(fetcher).fetch_rates(day),
                timeout=5,
            )
            await repo.upsert_fx_rates(
                [
                    (
                        day.isoformat(),
                        code,
                        rate,
                        "nbk",
                    )
                    for code, rate in rates.items()
                ]
            )
            inserted = True
        except Exception as e:
            _log_json("fx_prefetch_error", date=day.isoformat(), error=str(e))
    return inserted


async def process_recurring_due(
    repo,
    fetch_text=None,
    notifier=None,
) -> dict:
    """Process due recurring items and advance reminders per workspace timezone."""

    stats = {
        "items": 0,
        "auto_confirmed": 0,
        "pending_created": 0,
        "replayed": 0,
        "degraded": 0,
        "pending_notified": 0,
        "notified": 0,
    }
    table: FxRateTable | None = None
    workspaces = await repo.workspaces_with_timezones()
    for workspace in workspaces:
        try:
            try:
                tz = ZoneInfo(workspace["timezone"])
            except Exception as e:
                _log_json(
                    "cron_workspace_tz_error",
                    workspace_id=workspace["id"],
                    timezone=workspace["timezone"],
                    error=str(e),
                )
                continue
            ws_today = datetime.now(tz).date()
            ws_before = stats["pending_created"] + stats["degraded"]
            items = (
                await repo.due_recurring_items(
                    workspace["id"],
                    ws_today.isoformat(),
                )
            )[:DUE_ITEMS_PER_WORKSPACE_CAP]
            if items:
                due_dates = sorted(
                    {
                        row["next_due_date"]
                        for row in items
                        if not row["auto_confirm"]
                        and row["billing_amount_minor"] > 0
                        and row["billing_currency"] != row["pocket_currency"]
                    }
                )[:5]
                fetched = False
                if due_dates:
                    fetched = await prefetch_missing_rates(
                        repo,
                        [date.fromisoformat(d) for d in due_dates],
                        fetch_text,
                    )
                if table is None or fetched:
                    table = FxRateTable(await repo.all_fx_rates())
                for row in items:
                    stats["items"] += 1
                    try:
                        await _process_item(
                            repo,
                            table,
                            row,
                            ws_today,
                            stats,
                        )
                    except Exception as e:
                        name = str(row["name"]).replace("\n", " ").replace("\r", " ")
                        _log_json("cron_recurring_error", item=name, error=str(e))
            ws_new_pending = (stats["pending_created"] + stats["degraded"]) - ws_before
            if ws_new_pending > 0 and notifier is not None:
                try:
                    noun = "item" if ws_new_pending == 1 else "items"
                    delivered = await notifier.notify(
                        workspace["id"],
                        NotificationEvent(
                            kind="recurring_pending",
                            title="Recurring items need attention",
                            body=f"{ws_new_pending} recurring {noun} added to Needs Attention.",
                            url="/",
                            tag="recurring-pending",
                        ),
                    )
                    if delivered:
                        stats["pending_notified"] += 1
                except Exception as e:
                    _log_json(
                        "cron_notify_error",
                        workspace_id=workspace["id"],
                        kind="recurring_pending",
                        error=str(e),
                    )
            if notifier is not None:
                try:
                    upcoming = await repo.upcoming_recurring_for_notification(
                        workspace["id"],
                        ws_today.isoformat(),
                    )
                except Exception as e:
                    _log_json(
                        "cron_upcoming_query_error",
                        workspace_id=workspace["id"],
                        error=str(e),
                    )
                    upcoming = []
                for row in upcoming:
                    try:
                        amt_text = (
                            f"{format_minor(row['billing_amount_minor'], row['billing_currency'])}"
                            f" {row['billing_currency']}"
                            if row["billing_amount_minor"] > 0
                            else "Variable amount"
                        )
                        delivered = await notifier.notify(
                            workspace["id"],
                            NotificationEvent(
                                kind="recurring_upcoming",
                                title=f"Upcoming: {row['name']}",
                                body=f"{amt_text} due on {row['next_due_date']}.",
                                url="/recurring",
                                tag=f"recurring-{row['id']}-{row['next_due_date']}",
                            ),
                        )
                        if delivered:
                            await repo.mark_recurring_notified(
                                row["id"],
                                workspace["id"],
                                row["next_due_date"],
                            )
                            stats["notified"] += 1
                    except Exception as e:
                        _log_json(
                            "cron_notify_error",
                            workspace_id=workspace["id"],
                            kind="recurring_upcoming",
                            item_id=row["id"],
                            error=str(e),
                        )
        except Exception as e:
            _log_json(
                "cron_workspace_error",
                workspace_id=workspace["id"],
                error=str(e),
            )
    return stats
