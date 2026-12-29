import json
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from domain.errors import NotFound
from domain.models import (
    CURRENCY_DECIMALS,
    DomainValidationError,
    User,
    Workspace,
    parse_major_to_minor,
    validate_currency_code,
)
from domain.recurring import (
    INTERVAL_UNITS,
    advance_due_date,
    cadence_label,
    compute_upcoming_cash_needed,
    normalized_monthly_minor,
    validate_metadata,
    validate_recurring_item,
)
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from infra.fx_table import FxRateTable
from infra.repository import Repository

from web.deps import (
    CHECKBOX_ON,
    _require_category,
    _require_tag_ids,
    burn_view,
    combined_response,
    get_repo,
    parse_color,
    parse_name,
    parse_tx_date,
    rail_context,
    rate_table_for,
    render_template,
    require_pocket,
    require_same_origin,
    require_user,
    today_str,
)

router = APIRouter(dependencies=[Depends(require_same_origin)])


def _parse_interval(unit: str, count_raw: str) -> tuple[str, int]:
    if unit not in INTERVAL_UNITS:
        raise DomainValidationError("interval_unit", "Cadence must be month or year")
    try:
        count = int(count_raw)
    except ValueError:
        raise DomainValidationError("interval_count", "Interval count must be a number") from None
    if count < 1:
        raise DomainValidationError("interval_count", "Interval count must be 1 or more")
    return unit, count


def _parse_billing_amount(raw: str, currency: str) -> int:
    raw = raw.strip()
    if not raw:
        return 0
    minor = parse_major_to_minor(raw, currency)
    if minor < 0:
        raise DomainValidationError("billing_amount", "Billing amount must be zero or more")
    return minor


def _parse_notify_days(raw: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        days = int(raw)
    except ValueError:
        raise DomainValidationError(
            "notify_days_before", "Notify days must be a whole number"
        ) from None
    if days < 1 or days > 90:
        raise DomainValidationError("notify_days_before", "Notify days must be between 1 and 90")
    return days


def _metadata_from_form(keys: list[str], values: list[str]) -> dict:
    if len(keys) != len(values):
        raise DomainValidationError("metadata", "Metadata rows are malformed")
    metadata: dict[str, str] = {}
    for key, value in zip(
        keys,
        values,
        strict=True,
    ):
        key = key.strip()
        if not key:
            continue
        if key in metadata:
            raise DomainValidationError(
                "metadata",
                f"Duplicate metadata key: {key}",
            )
        metadata[key] = value.strip()
    return metadata


async def _pocket_currency(
    repo: Repository,
    pocket_id: str,
    workspace_id: str,
    *,
    active_only: bool = False,
) -> str:
    pocket = await require_pocket(repo, pocket_id, workspace_id, active_only=active_only)
    return pocket.currency


async def _attach_new_tag(
    repo: Repository,
    workspace_id: str,
    new_tag: str,
    new_tag_color: str,
    tag_ids: list[str],
) -> list[str]:
    if not new_tag.strip():
        return tag_ids
    await repo.create_tag(
        workspace_id,
        parse_name(new_tag),
        parse_color(new_tag_color) if new_tag_color else "#38bdf8",
    )
    tags = await repo.list_tags(workspace_id)
    created = next(
        (t for t in tags if t["name"] == new_tag.strip()),
        None,
    )
    if created:
        return [*tag_ids, created["id"]]
    return tag_ids


def _form_common(
    name: str,
    pocket_id: str,
    category_id: str,
    billing_amount: str,
    billing_currency: str,
    interval_count: str,
    interval_unit: str,
    next_due_date: str,
    auto_confirm: str,
    tag_ids: list[str],
    metadata_keys: list[str],
    metadata_values: list[str],
) -> dict:
    return {
        "name": parse_name(name),
        "pocket_id": pocket_id,
        "category_id": category_id or None,
        "billing_amount": billing_amount,
        "billing_currency": validate_currency_code(billing_currency),
        "interval_count": interval_count,
        "interval_unit": interval_unit,
        "next_due_date": next_due_date,
        "auto_confirm": auto_confirm == CHECKBOX_ON,
        "tag_ids": tag_ids,
        "metadata": _metadata_from_form(metadata_keys, metadata_values),
    }


def _item_views(items: list, today, referenced_ids: set[str] | None = None) -> list[dict]:
    ref_ids = referenced_ids or set()
    views = []
    for item in items:
        metadata = {}
        if item.metadata_json:
            try:
                metadata = json.loads(item.metadata_json)
            except json.JSONDecodeError:
                metadata = {}
        views.append(
            {
                "item": item,
                "cadence": cadence_label(item.interval_unit, item.interval_count),
                "monthly": normalized_monthly_minor(
                    item.billing_amount_minor, item.interval_unit, item.interval_count
                ),
                "metadata": metadata,
                "eligible_auto": item.billing_amount_minor > 0
                and item.billing_currency == item.pocket_currency,
                "days_until_due": (date.fromisoformat(item.next_due_date) - today).days,
                "has_history": item.id in ref_ids,
            }
        )
    return views


async def recurring_summary_fragment(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
    tag_id: str | None,
    *,
    items: list | None = None,
    all_items: list | None = None,
) -> HTMLResponse:
    if items is None:
        items = await repo.list_recurring_items(workspace.id, tag_id, include_tags=False)
    today = datetime.now(ZoneInfo(user.timezone)).date()
    table = await rate_table_for(request, repo)
    burn_items = all_items if all_items is not None else (items if not tag_id else None)
    burn = await burn_view(
        repo,
        workspace,
        table,
        user.display_currency,
        today,
        items=burn_items,
    )
    active = [i for i in items if i.is_active]
    cash_needed = compute_upcoming_cash_needed(active, today)
    return await render_template(
        request,
        "partials/recurring_summary.html",
        {
            "user": user,
            "burn": burn,
            "cash_needed": cash_needed,
            "oob": True,
        },
    )


async def recurring_tag_bar_fragment(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    tag_id: str | None,
) -> HTMLResponse:
    return await render_template(
        request,
        "partials/recurring_tag_bar.html",
        {
            "tags": await repo.list_tags(workspace.id),
            "active_tag": tag_id or "",
            "oob": True,
        },
    )


async def recurring_list_fragment(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
    tag_id: str | None,
    *,
    items: list | None = None,
    referenced_ids: set[str] | None = None,
) -> HTMLResponse:
    if items is None:
        items = await repo.list_recurring_items(workspace.id, tag_id)
    if referenced_ids is None:
        referenced_ids = await repo.list_referenced_recurring_ids(workspace.id)
    today = datetime.now(ZoneInfo(user.timezone)).date()
    return await render_template(
        request,
        "partials/recurring_list.html",
        {
            "views": _item_views(items, today, referenced_ids),
            "active_tag": tag_id or "",
            "oob": True,
        },
    )


@router.get(
    "/recurring",
    response_class=HTMLResponse,
)
async def recurring_page(
    request: Request,
    tag_id: str = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    snap = await repo.load_recurring_snapshot(
        workspace.id,
        tag_id or None,
    )
    table = FxRateTable(snap["fx_rates"])
    request.state.fx_table = table
    request.state.fx_meta = snap["fx_meta"]
    request.state.pocket_currencies = snap["pocket_currencies"]
    items = snap["items"]
    referenced_ids = snap["referenced_ids"]
    today = datetime.now(ZoneInfo(user.timezone)).date()
    burn = await burn_view(
        repo,
        workspace,
        table,
        user.display_currency,
        today,
        items=snap["all_items"],
    )
    active = [i for i in items if i.is_active]
    cash_needed = compute_upcoming_cash_needed(active, today)
    return await render_template(
        request,
        "recurring.html",
        {
            "user": user,
            "views": _item_views(items, today, referenced_ids),
            "tags": snap["tags"],
            "active_tag": tag_id or "",
            "today": today,
            "burn": burn,
            "cash_needed": cash_needed,
            **(
                await rail_context(
                    repo,
                    user,
                    workspace,
                    pocket_currencies=snap["pocket_currencies"],
                    fx_meta=snap["fx_meta"],
                )
            ),
        },
    )


@router.get(
    "/partials/recurring-new",
    response_class=HTMLResponse,
)
async def recurring_new_partial(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    cards = await repo.list_cards_with_pockets(workspace.id)
    return await render_template(
        request,
        "partials/recurring_edit_modal.html",
        {
            "mode": "new",
            "item": None,
            "view": None,
            "cards": cards,
            "has_active_pockets": any(not p.is_archived for c in cards for p in c.pockets),
            "categories": await repo.list_categories(workspace.id),
            "tags": await repo.list_tags(workspace.id),
            "currencies": sorted(CURRENCY_DECIMALS),
            "today": today_str(user),
            "active_tag": request.query_params.get("tag_id", ""),
        },
    )


@router.get(
    "/partials/recurring-edit/{item_id}",
    response_class=HTMLResponse,
)
async def recurring_edit_partial(
    request: Request,
    item_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    items = await repo.list_recurring_items(workspace.id)
    item = next(
        (i for i in items if i.id == item_id),
        None,
    )
    if item is None:
        raise NotFound("Recurring item")
    cards = await repo.list_cards_with_pockets(workspace.id)
    return await render_template(
        request,
        "partials/recurring_edit_modal.html",
        {
            "mode": "edit",
            "item": item,
            "view": _item_views(
                [item],
                datetime.now(ZoneInfo(user.timezone)).date(),
            )[0],
            "cards": cards,
            "has_active_pockets": any(not p.is_archived for c in cards for p in c.pockets),
            "categories": await repo.list_categories(workspace.id),
            "tags": await repo.list_tags(workspace.id),
            "currencies": sorted(CURRENCY_DECIMALS),
            "today": today_str(user),
            "active_tag": request.query_params.get("tag_id", ""),
        },
    )


async def _parse_recurring_form(
    repo: Repository,
    user: User,
    workspace: Workspace,
    *,
    name: str,
    pocket_id: str,
    category_id: str,
    billing_amount: str,
    billing_currency: str,
    interval_count: str,
    interval_unit: str,
    next_due_date: str,
    auto_confirm: str,
    notify_days_before: str,
    tag_ids: list[str],
    new_tag: str,
    new_tag_color: str,
    metadata_keys: list[str],
    metadata_values: list[str],
    active_only_pocket: bool,
) -> dict:
    form = _form_common(
        name,
        pocket_id,
        category_id,
        billing_amount,
        billing_currency,
        interval_count,
        interval_unit,
        next_due_date,
        auto_confirm,
        tag_ids,
        metadata_keys,
        metadata_values,
    )
    pocket_currency = await _pocket_currency(
        repo, pocket_id, workspace.id, active_only=active_only_pocket
    )
    unit, count = _parse_interval(
        form["interval_unit"],
        form["interval_count"],
    )
    amount_minor = _parse_billing_amount(
        form["billing_amount"],
        form["billing_currency"],
    )
    validate_recurring_item(
        amount_minor, form["billing_currency"], pocket_currency, form["auto_confirm"]
    )
    due = parse_tx_date(form["next_due_date"] or today_str(user), user)
    advance_due_date(
        date.fromisoformat(due),
        unit,
        count,
    )
    notify_days = _parse_notify_days(notify_days_before)
    metadata_json = validate_metadata(form["metadata"])
    category_final = await _require_category(
        repo,
        form["category_id"],
        workspace.id,
    )
    validated_tags = await _require_tag_ids(
        repo,
        form["tag_ids"],
        workspace.id,
    )
    tag_ids_final = await _attach_new_tag(
        repo, workspace.id, new_tag, new_tag_color, validated_tags
    )
    return {
        "name": form["name"],
        "category_id": category_final,
        "amount_minor": amount_minor,
        "billing_currency": form["billing_currency"],
        "unit": unit,
        "count": count,
        "due": due,
        "auto_confirm": form["auto_confirm"],
        "notify_days_before": notify_days,
        "metadata_json": metadata_json,
        "tag_ids": tag_ids_final,
    }


async def _recurring_refresh_response(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
    tag_filter: str | None,
    message: str,
    *,
    close_modal: bool = False,
) -> HTMLResponse:
    fragment = await recurring_list_fragment(
        request,
        repo,
        workspace,
        user,
        tag_filter,
    )
    summary = await recurring_summary_fragment(
        request,
        repo,
        workspace,
        user,
        tag_filter,
    )
    tag_bar = await recurring_tag_bar_fragment(
        request,
        repo,
        workspace,
        tag_filter,
    )
    events: dict[str, object] = {"showToast": {"message": message, "tone": "success"}}
    if close_modal:
        events["closeModal"] = True
    return await combined_response(
        summary,
        fragment,
        tag_bar,
        events=events,
    )


@router.post("/recurring")
async def create_recurring(
    request: Request,
    name: Annotated[str, Form()],
    pocket_id: Annotated[str, Form()],
    category_id: Annotated[str, Form()] = "",
    billing_amount: Annotated[str, Form()] = "",
    billing_currency: Annotated[str, Form()] = "",
    interval_count: Annotated[str, Form()] = "1",
    interval_unit: Annotated[str, Form()] = "month",
    next_due_date: Annotated[str, Form()] = "",
    auto_confirm: Annotated[str, Form()] = "",
    notify_days_before: Annotated[str, Form()] = "",
    tag_ids: Annotated[list[str] | None, Form()] = None,
    new_tag: Annotated[str, Form()] = "",
    new_tag_color: Annotated[str, Form()] = "#38bdf8",
    metadata_keys: Annotated[list[str] | None, Form()] = None,
    metadata_values: Annotated[list[str] | None, Form()] = None,
    active_tag: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    parsed = await _parse_recurring_form(
        repo,
        user,
        workspace,
        name=name,
        pocket_id=pocket_id,
        category_id=category_id,
        billing_amount=billing_amount,
        billing_currency=billing_currency,
        interval_count=interval_count,
        interval_unit=interval_unit,
        next_due_date=next_due_date,
        auto_confirm=auto_confirm,
        notify_days_before=notify_days_before,
        tag_ids=tag_ids or [],
        new_tag=new_tag,
        new_tag_color=new_tag_color,
        metadata_keys=metadata_keys or [],
        metadata_values=metadata_values or [],
        active_only_pocket=True,
    )
    await repo.create_recurring_item(
        workspace.id,
        pocket_id,
        parsed["category_id"],
        parsed["name"],
        parsed["amount_minor"],
        parsed["billing_currency"],
        parsed["unit"],
        parsed["count"],
        parsed["due"],
        parsed["auto_confirm"],
        parsed["metadata_json"],
        parsed["tag_ids"],
        notify_days_before=parsed["notify_days_before"],
    )
    return await _recurring_refresh_response(
        request,
        repo,
        workspace,
        user,
        active_tag or None,
        "Recurring item added",
        close_modal=True,
    )


@router.patch("/recurring/{item_id}")
async def update_recurring(
    request: Request,
    item_id: str,
    name: Annotated[str, Form()],
    pocket_id: Annotated[str, Form()],
    category_id: Annotated[str, Form()] = "",
    billing_amount: Annotated[str, Form()] = "",
    billing_currency: Annotated[str, Form()] = "",
    interval_count: Annotated[str, Form()] = "1",
    interval_unit: Annotated[str, Form()] = "month",
    next_due_date: Annotated[str, Form()] = "",
    auto_confirm: Annotated[str, Form()] = "",
    notify_days_before: Annotated[str, Form()] = "",
    is_active: Annotated[str, Form()] = "",
    tag_ids: Annotated[list[str] | None, Form()] = None,
    new_tag: Annotated[str, Form()] = "",
    new_tag_color: Annotated[str, Form()] = "#38bdf8",
    metadata_keys: Annotated[list[str] | None, Form()] = None,
    metadata_values: Annotated[list[str] | None, Form()] = None,
    active_tag: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    items = await repo.list_recurring_items(workspace.id)
    if not any(i.id == item_id for i in items):
        raise NotFound("Recurring item")
    is_active_flag = is_active == CHECKBOX_ON
    parsed = await _parse_recurring_form(
        repo,
        user,
        workspace,
        name=name,
        pocket_id=pocket_id,
        category_id=category_id,
        billing_amount=billing_amount,
        billing_currency=billing_currency,
        interval_count=interval_count,
        interval_unit=interval_unit,
        next_due_date=next_due_date,
        auto_confirm=auto_confirm,
        notify_days_before=notify_days_before,
        tag_ids=tag_ids or [],
        new_tag=new_tag,
        new_tag_color=new_tag_color,
        metadata_keys=metadata_keys or [],
        metadata_values=metadata_values or [],
        active_only_pocket=is_active_flag,
    )
    await repo.update_recurring_item(
        item_id,
        workspace.id,
        pocket_id,
        parsed["category_id"],
        parsed["name"],
        parsed["amount_minor"],
        parsed["billing_currency"],
        parsed["unit"],
        parsed["count"],
        parsed["due"],
        parsed["auto_confirm"],
        is_active_flag,
        parsed["metadata_json"],
        parsed["tag_ids"],
        notify_days_before=parsed["notify_days_before"],
    )
    return await _recurring_refresh_response(
        request,
        repo,
        workspace,
        user,
        active_tag or None,
        "Recurring item updated",
        close_modal=True,
    )


@router.post("/recurring/{item_id}/toggle-auto")
async def toggle_recurring_auto(
    request: Request,
    item_id: str,
    tag_id: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    items = await repo.list_recurring_items(workspace.id)
    item = next(
        (i for i in items if i.id == item_id),
        None,
    )
    if item is None:
        raise NotFound("Recurring item")
    new_auto = not item.auto_confirm
    validate_recurring_item(
        item.billing_amount_minor,
        item.billing_currency,
        item.pocket_currency,
        new_auto,
    )
    await repo.toggle_recurring_auto(item_id, workspace.id, new_auto)
    tag_filter = tag_id or None
    fragment = await recurring_list_fragment(
        request,
        repo,
        workspace,
        user,
        tag_filter,
    )
    summary = await recurring_summary_fragment(
        request,
        repo,
        workspace,
        user,
        tag_filter,
    )
    message = "Auto-confirm enabled" if new_auto else "Switched to Prompt mode"
    return await combined_response(
        summary,
        fragment,
        events={"showToast": {"message": message, "tone": "success"}},
    )


@router.post("/recurring/{item_id}/toggle-active")
async def toggle_recurring_active(
    request: Request,
    item_id: str,
    tag_id: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    items = await repo.list_recurring_items(workspace.id)
    item = next(
        (i for i in items if i.id == item_id),
        None,
    )
    if item is None:
        raise NotFound("Recurring item")
    new_active = not item.is_active
    await repo.set_recurring_active(item_id, workspace.id, new_active)
    message = "Recurring item resumed" if new_active else "Recurring item paused"
    return await _recurring_refresh_response(
        request,
        repo,
        workspace,
        user,
        tag_id or None,
        message,
    )


@router.delete("/recurring/{item_id}")
async def delete_recurring(
    request: Request,
    item_id: str,
    tag_id: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    items = await repo.list_recurring_items(workspace.id)
    if not any(i.id == item_id for i in items):
        raise NotFound("Recurring item")
    referenced = item_id in await repo.list_referenced_recurring_ids(workspace.id)
    await repo.delete_recurring_item(item_id, workspace.id)
    message = "Recurring item paused (history kept)" if referenced else "Recurring item deleted"
    return await _recurring_refresh_response(
        request,
        repo,
        workspace,
        user,
        tag_id or None,
        message,
    )
