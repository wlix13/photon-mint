import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from config import Config
from domain.currency import PIVOT_CURRENCY, compute_cross_rate, format_fx_rate
from domain.models import CURRENCY_DECIMALS, DomainValidationError, User, Workspace
from domain.receipt import parse_allowed_senders_json, validate_allowed_senders
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from infra.cron import default_fx_fetch, ingest_fx_rates
from infra.fx_table import FxRateTable
from infra.repository import Repository
from infra.webpush import parse_vapid_config

from web.deps import (
    TIMEZONE_CHOICES,
    cards_fragment,
    combined_response,
    currency_pills,
    get_config,
    get_repo,
    hero_fragment,
    invalidate_request_cache,
    month_bounds_for_today,
    parse_timezone,
    rail_context,
    rail_currencies_fragment,
    recent_fragment,
    render_template,
    require_same_origin,
    require_user,
    safe_urlsplit,
    seed_dashboard_state,
)
from web.routes_recurring import recurring_list_fragment, recurring_summary_fragment
from web.routes_transactions import (
    KIND_FILTERS,
    _month_bounds,
    filters_from_current_url,
    tx_rows_fragment,
    tx_summary_fragment,
)

router = APIRouter(dependencies=[Depends(require_same_origin)])

FX_REFRESH_MIN_INTERVAL_S = 3600
FETCHED_AT_FORMAT = "%Y-%m-%d %H:%M:%S"
SOURCE_ORDER = {"freedomkz": 0, "nbk": 1}


def _validate_display_currency(raw: str) -> str:
    raw = raw.strip().upper()
    if raw not in CURRENCY_DECIMALS:
        raise DomainValidationError("display_currency", "Unsupported currency")
    return raw


def _build_fx_view(
    user: User,
    latest_rates: list[dict],
    fx_meta: dict | None,
    pocket_currencies: list[str],
) -> dict:
    display_currency = user.display_currency
    fx_sources = sorted(
        {row["source"] for row in latest_rates if row.get("source")},
        key=lambda src: (SOURCE_ORDER.get(src, 2), src),
    )
    if not latest_rates:
        return {
            "fx_meta": fx_meta,
            "fx_sources": fx_sources,
            "fx_display_currency": display_currency,
            "fx_primary_rows": [],
            "fx_other_rows": [],
        }

    latest_by_currency: dict[str, dict] = {row["quote_currency"]: row for row in latest_rates}
    pivot_date = fx_meta.get("rate_date", "") if fx_meta else ""
    latest_by_currency.setdefault(
        PIVOT_CURRENCY,
        {
            "quote_currency": PIVOT_CURRENCY,
            "rate_per_usd": 1.0,
            "rate_date": pivot_date,
            "source": "pivot",
        },
    )
    display_row = latest_by_currency.get(display_currency)
    primary_codes = currency_pills(user, pocket_currencies)
    primary_set = set(primary_codes)

    def _make_row(code: str) -> dict:
        row = latest_by_currency[code]
        rate_per_usd = float(row["rate_per_usd"])
        from_usd = format_fx_rate(Decimal(str(rate_per_usd)))
        if code == display_currency:
            to_display = "1.00"
        elif display_row is not None:
            to_display = format_fx_rate(
                compute_cross_rate(rate_per_usd, float(display_row["rate_per_usd"]))
            )
        else:
            to_display = "--"
        return {
            "currency": code,
            "to_display": to_display,
            "from_usd": from_usd,
            "rate_date": row.get("rate_date", ""),
            "source": row.get("source", ""),
        }

    fx_primary_rows = [
        _make_row(code)
        for code in primary_codes
        if code in latest_by_currency and code != display_currency
    ]
    fx_other_rows = [
        _make_row(code)
        for code in sorted(latest_by_currency)
        if code not in primary_set and code != display_currency
    ]
    return {
        "fx_meta": fx_meta,
        "fx_sources": fx_sources,
        "fx_display_currency": display_currency,
        "fx_primary_rows": fx_primary_rows,
        "fx_other_rows": fx_other_rows,
    }


async def settings_context(
    repo: Repository,
    user: User,
    workspace: Workspace,
    *,
    request: Request | None = None,
) -> dict:
    snap = await repo.load_settings_snapshot(workspace.id)
    if request is not None:
        request.state.fx_meta = snap["fx_meta"]
        request.state.pocket_currencies = snap["pocket_currencies"]
    timezones = list(TIMEZONE_CHOICES)
    if user.timezone not in timezones:
        timezones.append(user.timezone)
    fx_view = _build_fx_view(
        user,
        snap["latest_fx_rates"],
        snap["fx_meta"],
        snap["pocket_currencies"],
    )
    config = get_config(request) if request is not None else None
    email_domain = config.email_domain if config is not None else None
    email_address = f"rcpt-{workspace.inbox_token}@{email_domain}" if email_domain else ""
    allowed_senders = parse_allowed_senders_json(workspace.allowed_senders_json)
    vapid = (
        parse_vapid_config(
            config.vapid_public_key,
            config.vapid_private_key,
            config.vapid_subject,
        )
        if config is not None
        else None
    )
    return {
        "user": user,
        "workspace": workspace,
        "currencies": sorted(CURRENCY_DECIMALS),
        "timezones": timezones,
        "categories": snap["categories"],
        "archived_categories": snap["archived_categories"],
        "tags": snap["tags"],
        "email_address": email_address,
        "email_domain_configured": bool(email_domain),
        "allowed_senders": allowed_senders,
        "allowed_senders_text": "\n".join(allowed_senders),
        "recent_emails": snap["recent_emails"],
        "vapid_public_key": vapid.public_key if vapid is not None else "",
        "push_configured": vapid is not None,
        "push_device_count": snap["push_device_count"],
        **fx_view,
        **(
            await rail_context(
                repo,
                user,
                workspace,
                pocket_currencies=snap["pocket_currencies"],
                fx_meta=snap["fx_meta"],
            )
        ),
    }


async def settings_section(
    request: Request,
    name: str,
    context: dict,
) -> HTMLResponse:
    return await render_template(
        request, f"partials/settings_{name}.html", {**context, "oob": True}
    )


@router.get(
    "/settings",
    response_class=HTMLResponse,
)
async def settings_page(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    return await render_template(
        request,
        "settings.html",
        await settings_context(repo, user, workspace, request=request),
    )


@router.post("/preferences")
async def update_preferences(
    request: Request,
    display_currency: Annotated[str, Form()],
    timezone: Annotated[str, Form()],
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    currency = _validate_display_currency(display_currency)
    tz = parse_timezone(timezone)
    await repo.update_user_preferences(user.id, currency, tz)
    user.display_currency = currency
    user.timezone = tz
    context = await settings_context(repo, user, workspace, request=request)
    section = await settings_section(request, "preferences", context)
    fx_section = await settings_section(request, "fx", context)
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
    return await combined_response(
        section,
        fx_section,
        hero,
        rail_pills,
        events={"showToast": {"message": "Preferences saved", "tone": "success"}},
    )


@router.post("/preferences/currency")
async def switch_display_currency(
    request: Request,
    currency: Annotated[str, Form()],
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    code = _validate_display_currency(currency)
    await repo.update_user_preferences(user.id, code, user.timezone)
    user.display_currency = code
    current_url = request.headers.get("hx-current-url", "")
    parsed = safe_urlsplit(current_url)
    path = parsed.path if parsed is not None else ""
    toast = {"showToast": {"message": f"Display currency: {code}", "tone": "success"}}
    if path == "/transactions":
        filters = filters_from_current_url(request, user)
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
        request.state.cards = snap["cards"]
        request.state.fx_table = FxRateTable(snap["fx_rates"])
        request.state.fx_meta = snap["fx_meta"]
        summary = await tx_summary_fragment(
            request,
            repo,
            workspace,
            user,
            filters["month"],
            month_rows=snap["month_rows"],
        )
        rows = await tx_rows_fragment(
            request,
            repo,
            workspace,
            user,
            filters,
            rows=snap["rows"],
        )
        rail_pills = await rail_currencies_fragment(
            request,
            repo,
            user,
            workspace,
        )
        return await combined_response(
            summary,
            rows,
            rail_pills,
            events=toast,
        )
    if path == "/recurring":
        qs = parse_qs(parsed.query) if parsed is not None else {}
        tag_id = qs.get("tag_id", [""])[0].strip() or None
        snap = await repo.load_recurring_snapshot(workspace.id, tag_id)
        request.state.fx_table = FxRateTable(snap["fx_rates"])
        request.state.fx_meta = snap["fx_meta"]
        request.state.pocket_currencies = snap["pocket_currencies"]
        summary = await recurring_summary_fragment(
            request,
            repo,
            workspace,
            user,
            tag_id,
            items=snap["items"],
            all_items=snap["all_items"],
        )
        rec_list = await recurring_list_fragment(
            request,
            repo,
            workspace,
            user,
            tag_id,
            items=snap["items"],
            referenced_ids=snap["referenced_ids"],
        )
        rail_pills = await rail_currencies_fragment(
            request,
            repo,
            user,
            workspace,
        )
        return await combined_response(
            summary,
            rec_list,
            rail_pills,
            events=toast,
        )
    if path == "/settings":
        context = await settings_context(repo, user, workspace, request=request)
        prefs = await settings_section(request, "preferences", context)
        fx_section = await settings_section(request, "fx", context)
        rail_pills = await rail_currencies_fragment(
            request,
            repo,
            user,
            workspace,
        )
        return await combined_response(
            prefs,
            fx_section,
            rail_pills,
            events=toast,
        )
    date_from, date_to = month_bounds_for_today(user)
    snap = await repo.load_dashboard_snapshot(workspace.id, date_from, date_to, 10)
    seed_dashboard_state(request, snap)
    hero = await hero_fragment(
        request,
        repo,
        user,
        workspace,
        month_rows=snap["month_rows"],
        recurring_items=snap["recurring_items"],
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
        rows=snap["recent"],
    )
    rail_pills = await rail_currencies_fragment(
        request,
        repo,
        user,
        workspace,
    )
    return await combined_response(
        hero,
        cards,
        recent,
        rail_pills,
        events=toast,
    )


@router.post("/fx/refresh")
async def fx_refresh(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
    config: Annotated[Config, Depends(get_config)] = None,
):
    user, workspace = user_ws
    today = datetime.now(ZoneInfo(user.timezone)).date()
    meta = await repo.latest_fx_meta_for_date(today.isoformat())
    if meta is not None and meta.get("fetched_at"):
        should_throttle = not (config.allrates_api_key and meta.get("source") != "freedomkz")
        if should_throttle:
            try:
                fetched_at = datetime.strptime(meta["fetched_at"], FETCHED_AT_FORMAT).replace(
                    tzinfo=UTC
                )
            except ValueError:
                fetched_at = None
            if (
                fetched_at is not None
                and (datetime.now(UTC) - fetched_at).total_seconds() < FX_REFRESH_MIN_INTERVAL_S
            ):
                context = await settings_context(repo, user, workspace, request=request)
                section = await settings_section(request, "fx", context)
                return await combined_response(
                    section,
                    events={
                        "showToast": {"message": "Rates refreshed recently", "tone": "warning"}
                    },
                )
    fetch_text = getattr(request.app.state, "fx_fetch", None) or default_fx_fetch()
    count = await ingest_fx_rates(
        repo,
        today,
        fetch_text,
        config.allrates_api_key,
    )
    invalidate_request_cache(request, "fx_table", "fx_meta")
    context = await settings_context(repo, user, workspace, request=request)
    section = await settings_section(request, "fx", context)
    rail_fx_meta = await render_template(
        request,
        "partials/rail_fx_meta.html",
        {"rail_fx_meta": context["rail_fx_meta"], "oob": True},
    )
    if count > 0:
        message, tone = f"Refreshed {count} rates", "success"
    else:
        message, tone = "No rates fetched", "warning"
    return await combined_response(
        section,
        rail_fx_meta,
        events={"showToast": {"message": message, "tone": tone}},
    )


@router.post("/settings/email-senders")
async def update_email_senders(
    request: Request,
    allowed_senders: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    validated = validate_allowed_senders(allowed_senders)
    encoded = json.dumps(validated)
    await repo.update_workspace_allowed_senders(workspace.id, encoded)
    workspace.allowed_senders_json = encoded
    context = await settings_context(repo, user, workspace, request=request)
    section = await settings_section(request, "email", context)
    return await combined_response(
        section,
        events={"showToast": {"message": "Allowed senders saved", "tone": "success"}},
    )
