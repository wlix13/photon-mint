from datetime import date
from typing import Annotated

from domain.errors import InsufficientBalance, NotFound
from domain.models import DomainValidationError, TxKind, User, Workspace, parse_major_to_minor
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


async def inbox_fragment(
    request: Request,
    repo: Repository,
    user: User,
    workspace: Workspace,
    *,
    pending: list[dict] | None = None,
) -> HTMLResponse:
    if pending is None:
        pending = await repo.pending_transactions(workspace.id)
    cards = await cards_for(request, repo, workspace.id)
    return await render_template(
        request,
        "partials/inbox_banner.html",
        {
            "pending": pending,
            "cards": cards,
            "oob": True,
        },
    )


@router.post("/inbox/{tx_id}/confirm")
async def inbox_confirm(
    request: Request,
    tx_id: str,
    amount: Annotated[str, Form()],
    pocket_id: Annotated[str, Form()],
    tx_date: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    category_id: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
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
    category = (
        await _require_category(repo, category_id, workspace.id)
        if category_id
        else row.get("category_id")
    )
    confirmed = await repo.confirm_pending(
        tx_id,
        workspace.id,
        amount_minor,
        pocket_id,
        date_value,
        category,
        parse_short_text(note, "note", 200) or row["note"],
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
