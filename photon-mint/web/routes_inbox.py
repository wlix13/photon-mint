from datetime import date
from typing import Annotated

from domain.errors import InsufficientBalance, NotFound
from domain.models import DomainValidationError, TxKind, User, Workspace, parse_major_to_minor
from domain.receipt import find_soft_duplicates
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from infra.cron import prefetch_missing_rates
from infra.repository import Repository

from web.deps import (
    _require_category,
    cards_for,
    cards_fragment,
    combined_response,
    get_repo,
    hero_fragment,
    invalidate_request_cache,
    month_bounds_for_today,
    parse_short_text,
    parse_tx_date,
    recent_fragment,
    render_template,
    require_pocket,
    require_same_origin,
    require_user,
    seed_dashboard_state,
)

router = APIRouter(dependencies=[Depends(require_same_origin)])


async def _refresh(
    request,
    repo,
    user,
    workspace,
    *,
    snap: dict | None = None,
) -> list:
    inbox = await inbox_fragment(
        request,
        repo,
        user,
        workspace,
        pending=snap["pending"] if snap is not None else None,
        categories=snap["categories"] if snap is not None else None,
    )
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
        month_rows=snap["month_rows"] if snap is not None else None,
        recurring_items=snap["recurring_items"] if snap is not None else None,
    )
    cards = await cards_fragment(
        request,
        repo,
        workspace,
        user,
    )
    recent = await recent_fragment(
        request,
        repo,
        workspace,
        user,
        rows=snap["recent"] if snap is not None else None,
    )
    return [
        inbox,
        hero,
        cards,
        recent,
    ]


async def _require_pending(
    repo: Repository,
    tx_id: str,
    workspace_id: str,
) -> dict:
    pending = await repo.pending_transactions(workspace_id)
    row = next(
        (r for r in pending if r["id"] == tx_id),
        None,
    )
    if row is None:
        raise NotFound("Pending transaction")
    return row


async def build_inbox_context(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    *,
    pending: list[dict] | None = None,
    categories: list[dict] | None = None,
    cards: list | None = None,
) -> dict:
    if pending is None:
        pending = await repo.pending_transactions(workspace.id)
    if cards is None:
        cards = await cards_for(request, repo, workspace.id)
    if categories is None:
        categories = await repo.list_categories(workspace.id)
    email_dates = [
        date.fromisoformat(row["tx_date"]) for row in pending if row.get("source") == "email"
    ]
    active_cat_ids = {c["id"] for c in categories}
    missing_cat_ids = {
        row["category_id"]
        for row in pending
        if row.get("category_id") and row["category_id"] not in active_cat_ids
    }
    archived_categories_by_id: dict[str, dict] = {}
    if missing_cat_ids:
        archived = await repo.list_archived_categories(workspace.id)
        archived_categories_by_id = {c["id"]: c for c in archived if c["id"] in missing_cat_ids}
    possible_duplicates: dict[str, str] = {}
    if email_dates:
        date_from = date.fromordinal(
            max(date.min.toordinal(), min(email_dates).toordinal() - 2)
        ).isoformat()
        date_to = date.fromordinal(
            min(date.max.toordinal(), max(email_dates).toordinal() + 2)
        ).isoformat()
        candidates = await repo.list_duplicate_candidates(workspace.id, date_from, date_to)
        possible_duplicates = find_soft_duplicates(pending, candidates)
    return {
        "pending": pending,
        "cards": cards,
        "categories": categories,
        "archived_categories_by_id": archived_categories_by_id,
        "possible_duplicates": possible_duplicates,
    }


async def inbox_fragment(
    request: Request,
    repo: Repository,
    user: User,
    workspace: Workspace,
    *,
    pending: list[dict] | None = None,
    categories: list[dict] | None = None,
) -> HTMLResponse:
    ctx = await build_inbox_context(
        request,
        repo,
        workspace,
        pending=pending,
        categories=categories,
    )
    return await render_template(
        request,
        "partials/inbox_banner.html",
        {**ctx, "oob": True},
    )


@router.post("/inbox/{tx_id}/confirm")
async def inbox_confirm(
    request: Request,
    tx_id: str,
    amount: Annotated[str, Form()],
    pocket_id: Annotated[str, Form()],
    tx_date: Annotated[str, Form()] = "",
    note: Annotated[str | None, Form()] = None,
    category_id: Annotated[str | None, Form()] = None,
    kind: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    form = await request.form()
    row = await _require_pending(repo, tx_id, workspace.id)
    pocket = await require_pocket(repo, pocket_id, workspace.id, active_only=True)
    amount_minor = parse_major_to_minor(amount, pocket.currency)
    if amount_minor <= 0:
        raise DomainValidationError("amount", "Amount must be greater than zero")
    resolved_kind = kind.strip().lower() if kind.strip() else row["kind"]
    if resolved_kind not in (TxKind.EXPENSE, TxKind.INCOME):
        raise DomainValidationError("kind", "Invalid transaction kind")
    date_value = parse_tx_date(
        tx_date or row["tx_date"],
        user,
    )
    if "category_id" not in form:
        category = row.get("category_id")
    elif not (category_id or "").strip():
        category = None
    else:
        submitted_cat = category_id.strip()
        if submitted_cat == row.get("category_id"):
            category = submitted_cat
        else:
            category = await _require_category(repo, submitted_cat, workspace.id)
    resolved_note = row["note"] if "note" not in form else parse_short_text(note or "", "note", 200)
    confirmed = await repo.confirm_pending(
        tx_id,
        workspace.id,
        amount_minor,
        pocket_id,
        date_value,
        category,
        resolved_note,
        kind=resolved_kind,
    )
    if not confirmed:
        await _require_pending(repo, tx_id, workspace.id)
        if resolved_kind == TxKind.EXPENSE:
            raise InsufficientBalance(pocket.card_name, pocket.currency, pocket.balance_minor)
        raise NotFound("Pending transaction")
    fetched_fx = await prefetch_missing_rates(
        repo,
        [date.fromisoformat(date_value)],
        fetch_text=getattr(request.app.state, "fx_fetch", None),
    )
    invalidate_request_cache(
        request,
        "cards",
        *(("fx_table", "fx_meta") if fetched_fx else ()),
    )
    date_from, date_to = month_bounds_for_today(user)
    snap = await repo.load_dashboard_snapshot(workspace.id, date_from, date_to, 10)
    seed_dashboard_state(request, snap)
    fragments = await _refresh(
        request,
        repo,
        user,
        workspace,
        snap=snap,
    )
    return await combined_response(
        *fragments,
        events={
            "showToast": {"message": "Transaction confirmed", "tone": "success"},
            "closeModal": True,
        },
    )


@router.post("/inbox/{tx_id}/skip")
async def inbox_skip(
    request: Request,
    tx_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    await _require_pending(repo, tx_id, workspace.id)
    await repo.skip_pending(tx_id, workspace.id)
    fragments = await _refresh(
        request,
        repo,
        user,
        workspace,
    )
    return await combined_response(
        *fragments,
        events={"showToast": {"message": "Occurrence skipped", "tone": "success"}},
    )


@router.post("/inbox/{tx_id}/cancel-recurring")
async def inbox_cancel_recurring(
    request: Request,
    tx_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    await _require_pending(repo, tx_id, workspace.id)
    await repo.cancel_recurring_pending(tx_id, workspace.id)
    fragments = await _refresh(
        request,
        repo,
        user,
        workspace,
    )
    return await combined_response(
        *fragments,
        events={"showToast": {"message": "Recurring item stopped", "tone": "success"}},
    )
