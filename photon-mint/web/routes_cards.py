from datetime import date
from typing import Annotated

from domain.errors import NotFound
from domain.ledger import validate_reconcile
from domain.models import (
    CURRENCY_DECIMALS,
    CategoryKind,
    DomainValidationError,
    User,
    Workspace,
    parse_major_to_minor,
    validate_currency_code,
)
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from infra.cron import prefetch_missing_rates
from infra.repository import Repository

from web.deps import (
    CHECKBOX_ON,
    cards_fragment,
    combined_response,
    get_repo,
    hero_fragment,
    invalidate_request_cache,
    month_bounds_for_today,
    parse_color,
    parse_name,
    parse_short_text,
    parse_tx_date,
    rail_currencies_fragment,
    recent_fragment,
    render_template,
    require_pocket,
    require_same_origin,
    require_user,
    seed_dashboard_state,
    today_str,
)
from web.routes_inbox import inbox_fragment

router = APIRouter(dependencies=[Depends(require_same_origin)])


async def find_card(
    repo: Repository,
    workspace_id: str,
    card_id: str,
):
    cards = await repo.list_cards_with_pockets(workspace_id)
    return next(
        (c for c in cards if c.id == card_id),
        None,
    )


def parse_opening_balance(raw: str, currency: str) -> int:
    raw = raw.strip()
    if not raw:
        return 0
    minor = parse_major_to_minor(raw, currency)
    if minor < 0:
        raise DomainValidationError("initial_balance", "Initial balance must be zero or more")
    return minor


def parse_pocket_rows(currencies: list[str], balances: list[str]) -> list[tuple[str, int]]:
    if len(currencies) != len(balances):
        raise DomainValidationError("pockets", "Pocket rows are malformed")
    rows: list[tuple[str, int]] = []
    seen: set[str] = set()
    for raw_currency, raw_balance in zip(
        currencies,
        balances,
        strict=True,
    ):
        raw_currency = raw_currency.strip()
        if not raw_currency and not raw_balance.strip():
            continue
        currency = validate_currency_code(raw_currency)
        if currency in seen:
            raise DomainValidationError(
                "pockets",
                f"Duplicate pocket currency: {currency}",
            )
        seen.add(currency)
        rows.append(
            (
                currency,
                parse_opening_balance(raw_balance, currency),
            )
        )
    return rows


@router.get(
    "/partials/quick-add",
    response_class=HTMLResponse,
)
async def quick_add_partial(
    request: Request,
    tab: str = "spent",
    pocket_id: str = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    if tab not in (
        "spent",
        "received",
        "transfer",
    ):
        tab = "spent"
    user, workspace = user_ws
    snap = await repo.load_quick_add_snapshot(workspace.id)
    cards = snap["cards"]
    categories = snap["categories"]
    return await render_template(
        request,
        "partials/quick_add_modal.html",
        {
            "user": user,
            "cards": cards,
            "tab": tab,
            "preselected_pocket_id": pocket_id,
            "expense_categories": [
                c for c in categories if c["kind"] in (CategoryKind.EXPENSE, CategoryKind.BOTH)
            ],
            "income_categories": [
                c for c in categories if c["kind"] in (CategoryKind.INCOME, CategoryKind.BOTH)
            ],
            "currencies": sorted(CURRENCY_DECIMALS),
            "has_active_pockets": any(not p.is_archived for c in cards for p in c.pockets),
            "today": today_str(user),
        },
    )


@router.get(
    "/partials/card-new",
    response_class=HTMLResponse,
)
async def card_new_partial(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
):
    return await render_template(
        request,
        "partials/card_modal.html",
        {
            "mode": "new",
            "card": None,
            "currencies": sorted(CURRENCY_DECIMALS),
        },
    )


@router.get(
    "/partials/card-edit/{card_id}",
    response_class=HTMLResponse,
)
async def card_edit_partial(
    request: Request,
    card_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    card = await find_card(repo, workspace.id, card_id)
    if card is None:
        raise NotFound("Card")
    return await render_template(
        request,
        "partials/card_modal.html",
        {
            "mode": "edit",
            "card": card,
            "currencies": sorted(CURRENCY_DECIMALS),
        },
    )


@router.post("/cards")
async def create_card(
    request: Request,
    name: Annotated[str, Form()],
    institution: Annotated[str, Form()] = "",
    match_hints: Annotated[str, Form()] = "",
    color_hex: Annotated[str, Form()] = "#2dd4bf",
    include_in_total: Annotated[str, Form()] = "",
    pocket_currency: Annotated[list[str] | None, Form()] = None,
    pocket_balance: Annotated[list[str] | None, Form()] = None,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    rows = parse_pocket_rows(
        pocket_currency or [],
        pocket_balance or [],
    )
    await repo.create_card(
        workspace.id,
        parse_name(name),
        parse_short_text(institution, "institution", 60),
        parse_color(color_hex),
        include_in_total == CHECKBOX_ON,
        rows,
        match_hints=parse_short_text(match_hints, "match_hints", 200),
    )
    invalidate_request_cache(request, "cards", "pocket_currencies")
    date_from, date_to = month_bounds_for_today(user)
    snap = await repo.load_dashboard_snapshot(workspace.id, date_from, date_to, 10)
    seed_dashboard_state(request, snap)
    cards = await cards_fragment(
        request,
        repo,
        workspace,
        user,
    )
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
        month_rows=snap["month_rows"],
        recurring_items=snap["recurring_items"],
    )
    rail_pills = await rail_currencies_fragment(
        request,
        repo,
        user,
        workspace,
    )
    inbox = await inbox_fragment(
        request,
        repo,
        user,
        workspace,
        pending=snap["pending"],
    )
    return await combined_response(
        cards,
        hero,
        rail_pills,
        inbox,
        events={
            "showToast": {"message": "Card created", "tone": "success"},
            "closeModal": True,
        },
    )


@router.patch("/cards/{card_id}")
async def update_card(
    request: Request,
    card_id: str,
    name: Annotated[str, Form()],
    institution: Annotated[str, Form()] = "",
    match_hints: Annotated[str, Form()] = "",
    color_hex: Annotated[str, Form()] = "#2dd4bf",
    include_in_total: Annotated[str, Form()] = "",
    sort_order: Annotated[int, Form()] = 0,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    card = await find_card(repo, workspace.id, card_id)
    if card is None:
        raise NotFound("Card")
    await repo.update_card(
        card_id,
        workspace.id,
        parse_name(name),
        parse_short_text(institution, "institution", 60),
        parse_color(color_hex),
        include_in_total == CHECKBOX_ON,
        sort_order,
        card.is_archived,
        match_hints=parse_short_text(match_hints, "match_hints", 200),
    )
    invalidate_request_cache(request, "cards", "archived_cards", "pocket_currencies")
    cards = await cards_fragment(
        request,
        repo,
        workspace,
        user,
    )
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
    )
    recent = await recent_fragment(
        request,
        repo,
        workspace,
        user,
    )
    inbox = await inbox_fragment(
        request,
        repo,
        user,
        workspace,
    )
    return await combined_response(
        cards,
        hero,
        recent,
        inbox,
        events={
            "showToast": {"message": "Card updated", "tone": "success"},
            "closeModal": True,
        },
    )


@router.post("/cards/{card_id}/archive")
async def archive_card(
    request: Request,
    card_id: str,
    archive: Annotated[str, Form()],
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    archive_flag = archive == "1"
    await repo.archive_card(card_id, workspace.id, archive_flag)
    invalidate_request_cache(request, "cards", "archived_cards", "pocket_currencies")
    cards = await cards_fragment(
        request,
        repo,
        workspace,
        user,
    )
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
    )
    recent = await recent_fragment(
        request,
        repo,
        workspace,
        user,
    )
    rail_pills = await rail_currencies_fragment(
        request,
        repo,
        user,
        workspace,
    )
    inbox = await inbox_fragment(
        request,
        repo,
        user,
        workspace,
    )
    message = "Card archived" if archive_flag else "Card restored"
    events: dict[str, object] = {"showToast": {"message": message, "tone": "success"}}
    if archive_flag:
        events["closeModal"] = True
    return await combined_response(
        cards,
        hero,
        recent,
        rail_pills,
        inbox,
        events=events,
    )


@router.get(
    "/partials/pocket-add/{card_id}",
    response_class=HTMLResponse,
)
async def pocket_add_partial(
    request: Request,
    card_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    card = await find_card(repo, workspace.id, card_id)
    if card is None:
        raise NotFound("Card")
    existing = {p.currency for p in card.pockets}
    return await render_template(
        request,
        "partials/pocket_add_modal.html",
        {
            "card": card,
            "currencies": [c for c in sorted(CURRENCY_DECIMALS) if c not in existing],
        },
    )


@router.post("/cards/{card_id}/pockets")
async def add_pocket(
    request: Request,
    card_id: str,
    currency: Annotated[str, Form()],
    initial_balance: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    card = await find_card(repo, workspace.id, card_id)
    if card is None:
        raise NotFound("Card")
    code = validate_currency_code(currency)
    opening = parse_opening_balance(initial_balance, code)
    await repo.add_pocket(
        card_id,
        workspace.id,
        code,
        opening,
    )
    invalidate_request_cache(request, "cards", "pocket_currencies")
    cards = await cards_fragment(
        request,
        repo,
        workspace,
        user,
    )
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
    )
    rail_pills = await rail_currencies_fragment(
        request,
        repo,
        user,
        workspace,
    )
    inbox = await inbox_fragment(
        request,
        repo,
        user,
        workspace,
    )
    return await combined_response(
        cards,
        hero,
        rail_pills,
        inbox,
        events={
            "showToast": {"message": f"Pocket {code} added", "tone": "success"},
            "closeModal": True,
        },
    )


@router.patch("/pockets/{pocket_id}")
async def archive_pocket(
    request: Request,
    pocket_id: str,
    archive: Annotated[str, Form()],
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    await require_pocket(repo, pocket_id, workspace.id)
    archive_flag = archive == "1"
    await repo.archive_pocket(pocket_id, workspace.id, archive_flag)
    invalidate_request_cache(request, "cards", "pocket_currencies")
    cards = await cards_fragment(
        request,
        repo,
        workspace,
        user,
    )
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
    )
    rail_pills = await rail_currencies_fragment(
        request,
        repo,
        user,
        workspace,
    )
    inbox = await inbox_fragment(
        request,
        repo,
        user,
        workspace,
    )
    message = "Pocket archived" if archive_flag else "Pocket restored"
    return await combined_response(
        cards,
        hero,
        rail_pills,
        inbox,
        events={"showToast": {"message": message, "tone": "success"}},
    )


@router.get(
    "/partials/reconcile/{pocket_id}",
    response_class=HTMLResponse,
)
async def reconcile_partial(
    request: Request,
    pocket_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    pocket = await require_pocket(repo, pocket_id, workspace.id)
    return await render_template(
        request,
        "partials/reconcile_modal.html",
        {"pocket": pocket, "today": today_str(user)},
    )


@router.post("/pockets/{pocket_id}/reconcile")
async def reconcile(
    request: Request,
    pocket_id: str,
    target_balance: Annotated[str, Form()],
    note: Annotated[str, Form()] = "",
    tx_date: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    pocket = await require_pocket(repo, pocket_id, workspace.id, active_only=True)
    command = validate_reconcile(pocket, target_balance, parse_short_text(note, "note", 200))
    date_value = parse_tx_date(
        tx_date or today_str(user),
        user,
    )
    await repo.reconcile_pocket(
        pocket_id, workspace.id, user.id, command.target_balance_minor, date_value, command.note
    )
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
    cards = await cards_fragment(
        request,
        repo,
        workspace,
        user,
    )
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
    )
    recent = await recent_fragment(
        request,
        repo,
        workspace,
        user,
    )
    return await combined_response(
        cards,
        hero,
        recent,
        events={
            "showToast": {"message": "Balance updated", "tone": "success"},
            "closeModal": True,
        },
    )
