import calendar
from datetime import date
from typing import Annotated
from urllib.parse import parse_qs

from domain.errors import NotFound
from domain.ledger import (
    validate_expense,
    validate_income,
    validate_original_billing,
    validate_transfer,
)
from domain.models import (
    CURRENCY_DECIMALS,
    CategoryKind,
    DomainValidationError,
    TxKind,
    User,
    Workspace,
    parse_major_to_minor,
)
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from infra.cron import prefetch_missing_rates
from infra.fx_table import FxRateTable
from infra.repository import Repository

from web.deps import (
    _require_category,
    cards_fragment,
    combined_response,
    convert_tx_rows,
    currency_pills,
    get_repo,
    hero_fragment,
    hx_headers,
    invalidate_request_cache,
    merge_transfer_rows,
    month_bounds,
    month_str,
    month_totals_view,
    parse_short_text,
    parse_tx_date,
    rail_context,
    rate_table_for,
    recent_fragment,
    render_template,
    require_pocket,
    require_same_origin,
    require_user,
    safe_urlsplit,
    today_str,
)

router = APIRouter(dependencies=[Depends(require_same_origin)])

KIND_FILTERS = {
    "spent": TxKind.EXPENSE,
    "received": TxKind.INCOME,
    "transfer": "transfer",
    "adjusted": TxKind.ADJUSTMENT,
}


def _month_bounds(month: str) -> tuple[str, str]:
    return month_bounds(month)


def _shift_month(month: str, delta: int) -> str:
    year, mon = int(month[:4]), int(month[5:7]) + delta
    year, mon = year + (mon - 1) // 12, (mon - 1) % 12 + 1
    return f"{year}-{mon:02d}"


def _month_label(month: str) -> str:
    year, mon = int(month[:4]), int(month[5:7])
    return f"{calendar.month_name[mon]} {year}"


def _clean_filters(
    month: str = "",
    card_id: str = "",
    pocket_id: str = "",
    category_id: str = "",
    kind: str = "",
    q: str = "",
) -> dict[str, str | None]:
    month = month.strip()
    if month:
        try:
            date.fromisoformat(f"{month}-01")
        except ValueError:
            raise DomainValidationError("month", "Month must be YYYY-MM") from None
    else:
        month = None
    return {
        "month": month,
        "card_id": card_id.strip() or None,
        "pocket_id": pocket_id.strip() or None,
        "category_id": category_id.strip() or None,
        "kind": kind.strip() or None,
        "q": q.strip() or None,
    }


def filters_from_current_url(request: Request, user: User) -> dict[str, str | None]:
    parsed = safe_urlsplit(request.headers.get("hx-current-url", ""))
    qs = parse_qs(parsed.query) if parsed is not None else {}
    raw = {
        key: qs.get(key, [""])[0]
        for key in ("month", "card_id", "pocket_id", "category_id", "kind", "q")
    }
    try:
        filters = _clean_filters(**raw)
    except DomainValidationError:
        filters = _clean_filters()
    filters["month"] = filters["month"] or month_str(user)
    return filters


async def tx_rows_fragment(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
    filters: dict,
    *,
    rows: list[dict] | None = None,
) -> HTMLResponse:
    if rows is None:
        date_from, date_to = _month_bounds(filters["month"])
        rows = await repo.list_transactions(
            workspace.id,
            date_from,
            date_to,
            filters.get("pocket_id"),
            filters.get("category_id"),
            KIND_FILTERS.get(filters.get("kind", "")),
            filters.get("q"),
            filters.get("card_id"),
        )
    merged = merge_transfer_rows(rows)
    table = await rate_table_for(request, repo)
    converted = await convert_tx_rows(merged, user.display_currency, table)
    return await render_template(
        request,
        "partials/tx_rows.html",
        {
            "rows": merged,
            "converted": converted,
            "display_currency": user.display_currency,
            "filters": filters,
            "oob": True,
        },
    )


async def tx_summary_fragment(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
    month: str,
    *,
    month_rows: list[dict] | None = None,
) -> HTMLResponse:
    date_from, date_to = _month_bounds(month)
    table = await rate_table_for(request, repo)
    totals = await month_totals_view(
        repo,
        workspace.id,
        date_from,
        date_to,
        user.display_currency,
        table,
        rows=month_rows,
    )
    return await render_template(
        request,
        "partials/tx_summary.html",
        {
            "totals": totals,
            "user": user,
            "oob": True,
        },
    )


async def _tx_mutation_response(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
    message: str,
    *,
    tx_date: str | None = None,
    filters: dict[str, str | None] | None = None,
    close_modal: bool = True,
) -> HTMLResponse:
    fetched_fx = False
    if tx_date is not None:
        fetched_fx = await prefetch_missing_rates(
            repo,
            [date.fromisoformat(tx_date)],
            fetch_text=getattr(request.app.state, "fx_fetch", None),
        )
    invalidate_request_cache(
        request,
        "cards",
        *(("fx_table", "fx_meta") if fetched_fx else ()),
    )
    events: dict[str, object] = {"showToast": {"message": message, "tone": "success"}}
    if close_modal:
        events["closeModal"] = True
    parsed_url = safe_urlsplit(request.headers.get("hx-current-url", ""))
    path = parsed_url.path if parsed_url is not None else ""
    if path == "/transactions":
        active_filters = filters if filters is not None else filters_from_current_url(request, user)
        rows = await tx_rows_fragment(
            request,
            repo,
            workspace,
            user,
            active_filters,
        )
        summary = await tx_summary_fragment(
            request,
            repo,
            workspace,
            user,
            active_filters["month"],
        )
        return await combined_response(rows, summary, events=events)
    if filters is None:
        if path not in ("", "/"):
            return HTMLResponse("", headers=hx_headers(**events))
        hero = await hero_fragment(request, repo, user, workspace)
        cards = await cards_fragment(request, repo, workspace, user)
        recent = await recent_fragment(request, repo, workspace, user)
        return await combined_response(hero, cards, recent, events=events)
    rows = await tx_rows_fragment(request, repo, workspace, user, filters)
    summary = await tx_summary_fragment(request, repo, workspace, user, filters["month"])
    hero = await hero_fragment(request, repo, user, workspace)
    cards = await cards_fragment(request, repo, workspace, user)
    recent = await recent_fragment(request, repo, workspace, user)
    return await combined_response(rows, summary, hero, cards, recent, events=events)


@router.post("/transactions")
async def create_transaction(
    request: Request,
    kind: Annotated[str, Form()],
    pocket_id: Annotated[str, Form()],
    amount: Annotated[str, Form()],
    original_amount: Annotated[str, Form()] = "",
    original_currency: Annotated[str, Form()] = "",
    category_id: Annotated[str, Form()] = "",
    tx_date: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    pocket = await require_pocket(repo, pocket_id, workspace.id, active_only=True)
    category = await _require_category(
        repo,
        category_id or None,
        workspace.id,
    )
    date_value = parse_tx_date(
        tx_date or today_str(user),
        user,
    )
    clean_note = parse_short_text(note, "note", 200)
    if kind == TxKind.EXPENSE:
        command = validate_expense(
            pocket,
            amount,
            original_amount or None,
            original_currency or None,
            date_value,
            clean_note,
            category,
        )
        await repo.create_expense(
            workspace.id,
            user.id,
            command.pocket_id,
            command.amount_minor,
            command.original.amount_minor if command.original else None,
            command.original.currency if command.original else None,
            command.tx_date,
            command.note,
            command.category_id,
        )
        message = "Expense saved"
    elif kind == TxKind.INCOME:
        command = validate_income(
            pocket,
            amount,
            date_value,
            clean_note,
            category,
        )
        await repo.create_income(
            workspace.id,
            user.id,
            command.pocket_id,
            command.amount_minor,
            command.tx_date,
            command.note,
            command.category_id,
        )
        message = "Income saved"
    else:
        raise DomainValidationError("kind", "Kind must be expense or income")
    return await _tx_mutation_response(
        request,
        repo,
        workspace,
        user,
        message,
        tx_date=date_value,
    )


@router.post("/transactions/transfer")
async def create_transfer(
    request: Request,
    source_pocket_id: Annotated[str, Form()],
    dest_pocket_id: Annotated[str, Form()],
    out_amount: Annotated[str, Form()],
    in_amount: Annotated[str, Form()],
    tx_date: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    source = await require_pocket(repo, source_pocket_id, workspace.id, active_only=True)
    dest = await require_pocket(repo, dest_pocket_id, workspace.id, active_only=True)
    date_value = parse_tx_date(
        tx_date or today_str(user),
        user,
    )
    command = validate_transfer(
        source,
        dest,
        out_amount,
        in_amount,
        date_value,
        parse_short_text(note, "note", 200),
    )
    await repo.create_transfer(
        workspace.id,
        user.id,
        command.source_pocket_id,
        command.dest_pocket_id,
        command.out_amount_minor,
        command.in_amount_minor,
        command.tx_date,
        command.note,
    )
    return await _tx_mutation_response(
        request,
        repo,
        workspace,
        user,
        "Transfer saved",
        tx_date=date_value,
    )


@router.get(
    "/transactions",
    response_class=HTMLResponse,
)
async def transactions_page(
    request: Request,
    month: str = "",
    card_id: str = "",
    pocket_id: str = "",
    category_id: str = "",
    kind: str = "",
    q: str = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    filters = _clean_filters(
        month,
        card_id,
        pocket_id,
        category_id,
        kind,
        q,
    )
    if not filters["month"]:
        filters["month"] = month_str(user)
    date_from, date_to = _month_bounds(filters["month"])
    snap = await repo.load_transactions_snapshot(
        workspace.id,
        date_from,
        date_to,
        filters["pocket_id"],
        filters["category_id"],
        KIND_FILTERS.get(filters["kind"]) if filters["kind"] else None,
        filters["q"],
        filters["card_id"],
    )
    rows = snap["rows"]
    table = FxRateTable(snap["fx_rates"])
    cards = snap["cards"]
    categories = snap["categories"]
    request.state.cards = cards
    request.state.fx_table = table
    request.state.fx_meta = snap["fx_meta"]
    totals = await month_totals_view(
        repo,
        workspace.id,
        date_from,
        date_to,
        user.display_currency,
        table,
        rows=snap["month_rows"],
    )
    merged = merge_transfer_rows(rows)
    converted = await convert_tx_rows(merged, user.display_currency, table)
    return await render_template(
        request,
        "transactions.html",
        {
            "user": user,
            "currency_pills": currency_pills(
                user, {p.currency for c in cards for p in c.pockets if not p.is_archived}
            ),
            "rows": merged,
            "converted": converted,
            "display_currency": user.display_currency,
            "filters": filters,
            "prev_month": _shift_month(
                filters["month"],
                -1,
            ),
            "next_month": _shift_month(
                filters["month"],
                1,
            ),
            "month_label": _month_label(filters["month"]),
            "cards": cards,
            "categories": categories,
            "totals": totals,
            **(await rail_context(repo, user, workspace, cards, fx_meta=snap["fx_meta"])),
        },
    )


@router.get(
    "/partials/tx-edit/{tx_id}",
    response_class=HTMLResponse,
)
async def tx_edit_partial(
    request: Request,
    tx_id: str,
    month: str = "",
    card_id: str = "",
    pocket_id: str = "",
    category_id: str = "",
    kind: str = "",
    q: str = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    _user, workspace = user_ws
    tx = await repo.get_transaction(tx_id, workspace.id)
    if tx is None:
        raise NotFound("Transaction")
    if tx.kind == TxKind.ADJUSTMENT:
        raise DomainValidationError("kind", "Adjustments are updated via Set Real Balance")
    filters = _clean_filters(
        month,
        card_id,
        pocket_id,
        category_id,
        kind,
        q,
    )
    filters["month"] = filters["month"] or ""
    context = {"tx": tx, "filters": filters}
    if tx.kind in (TxKind.TRANSFER_OUT, TxKind.TRANSFER_IN) and tx.transfer_group_id:
        pair_rows = await repo.get_transfer_pair(tx.transfer_group_id, workspace.id)
        out = next(
            (t for t in pair_rows if t.kind == TxKind.TRANSFER_OUT),
            None,
        )
        incoming = next(
            (t for t in pair_rows if t.kind == TxKind.TRANSFER_IN),
            None,
        )
        if out is None or incoming is None:
            raise NotFound("Transfer pair")
        source = await require_pocket(repo, out.pocket_id, workspace.id)
        dest = await require_pocket(repo, incoming.pocket_id, workspace.id)
        context.update(
            {
                "tx": out,
                "pair": incoming,
                "source": source,
                "dest": dest,
                "is_transfer": True,
            }
        )
    else:
        cards = await repo.list_cards_with_pockets(workspace.id)
        categories = await repo.list_categories(workspace.id)
        context.update(
            {
                "cards": cards,
                "expense_categories": [
                    c for c in categories if c["kind"] in (CategoryKind.EXPENSE, CategoryKind.BOTH)
                ],
                "income_categories": [
                    c for c in categories if c["kind"] in (CategoryKind.INCOME, CategoryKind.BOTH)
                ],
                "currencies": sorted(CURRENCY_DECIMALS),
                "is_transfer": False,
            }
        )
    return await render_template(request, "partials/tx_edit_modal.html", context)


@router.patch("/transactions/{tx_id}")
async def edit_transaction(
    request: Request,
    tx_id: str,
    month: Annotated[str, Form()] = "",
    card_id: Annotated[str, Form()] = "",
    filter_pocket_id: Annotated[str, Form()] = "",
    filter_category_id: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = "",
    q: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
    pocket_id: Annotated[str, Form()] = "",
    original_amount: Annotated[str, Form()] = "",
    original_currency: Annotated[str, Form()] = "",
    out_amount: Annotated[str, Form()] = "",
    in_amount: Annotated[str, Form()] = "",
    category_id: Annotated[str, Form()] = "",
    tx_date: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    tx = await repo.get_transaction(tx_id, workspace.id)
    if tx is None:
        raise NotFound("Transaction")
    date_value = parse_tx_date(
        tx_date or today_str(user),
        user,
    )
    clean_note = parse_short_text(note, "note", 200)
    if tx.kind in (TxKind.TRANSFER_OUT, TxKind.TRANSFER_IN) and tx.transfer_group_id:
        pair_rows = await repo.get_transfer_pair(tx.transfer_group_id, workspace.id)
        out = next(
            (t for t in pair_rows if t.kind == TxKind.TRANSFER_OUT),
            None,
        )
        incoming = next(
            (t for t in pair_rows if t.kind == TxKind.TRANSFER_IN),
            None,
        )
        if out is None or incoming is None:
            raise NotFound("Transfer pair")
        source = await require_pocket(repo, out.pocket_id, workspace.id, active_only=True)
        dest = await require_pocket(repo, incoming.pocket_id, workspace.id, active_only=True)
        command = validate_transfer(
            source,
            dest,
            out_amount,
            in_amount,
            date_value,
            clean_note,
        )
        await repo.edit_transfer_pair(
            tx.transfer_group_id,
            workspace.id,
            command.out_amount_minor,
            command.in_amount_minor,
            command.tx_date,
            command.note,
        )
        message = "Transfer updated"
    else:
        if tx.kind == TxKind.ADJUSTMENT:
            raise DomainValidationError("kind", "Adjustments are updated via Set Real Balance")
        target_pocket = await require_pocket(repo, pocket_id, workspace.id, active_only=True)
        category = await _require_category(
            repo,
            category_id or None,
            workspace.id,
        )
        minor = parse_major_to_minor(amount, target_pocket.currency)
        if minor <= 0:
            raise DomainValidationError("amount", "Amount must be greater than zero")
        original = None
        if tx.kind == TxKind.EXPENSE:
            original = validate_original_billing(
                target_pocket,
                original_amount or None,
                original_currency or None,
            )
        await repo.edit_transaction(
            tx_id,
            workspace.id,
            minor,
            target_pocket.id,
            date_value,
            category,
            clean_note,
            original.amount_minor if original else None,
            original.currency if original else None,
        )
        message = "Transaction updated"
    filters = _clean_filters(
        month,
        card_id,
        filter_pocket_id,
        filter_category_id,
        kind,
        q,
    )
    filters["month"] = filters["month"] or month_str(user)
    return await _tx_mutation_response(
        request,
        repo,
        workspace,
        user,
        message,
        tx_date=date_value,
        filters=filters,
    )


@router.delete("/transactions/{tx_id}")
async def delete_transaction(
    request: Request,
    tx_id: str,
    month: Annotated[str, Form()] = "",
    card_id: Annotated[str, Form()] = "",
    filter_pocket_id: Annotated[str, Form()] = "",
    filter_category_id: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = "",
    q: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    tx = await repo.get_transaction(tx_id, workspace.id)
    if tx is None:
        raise NotFound("Transaction")
    if tx.kind in (TxKind.TRANSFER_OUT, TxKind.TRANSFER_IN) and tx.transfer_group_id:
        await repo.delete_transfer_pair(tx.transfer_group_id, workspace.id)
        message = "Transfer deleted"
    else:
        await repo.delete_transaction(tx_id, workspace.id)
        message = "Transaction deleted"
    filters = _clean_filters(
        month,
        card_id,
        filter_pocket_id,
        filter_category_id,
        kind,
        q,
    )
    filters["month"] = filters["month"] or month_str(user)
    return await _tx_mutation_response(
        request,
        repo,
        workspace,
        user,
        message,
        filters=filters,
        close_modal=False,
    )
