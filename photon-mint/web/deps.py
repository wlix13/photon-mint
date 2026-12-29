import calendar
import json
from collections.abc import Iterable
from datetime import date, datetime
from inspect import isawaitable
from pathlib import Path
from urllib.parse import SplitResult, urlsplit
from zoneinfo import ZoneInfo

from config import Config, Environment
from domain.currency import convert_minor
from domain.errors import NotFound
from domain.models import DomainValidationError, Pocket, TxKind, User, Workspace, format_minor
from domain.recurring import normalized_monthly_minor
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from infra.d1_repo import D1Repository
from infra.fx_table import FxRateTable
from infra.repository import Repository
from infra.webpush import parse_vapid_config
from jinja2 import Environment as JinjaEnvironment
from jinja2 import FileSystemLoader, select_autoescape

TEMPLATES_DIR = Path(__file__).parent.parent / "templates"
_UNSET = object()

templates = Jinja2Templates(
    env=JinjaEnvironment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html"]),
        auto_reload=False,
    )
)
templates.env.filters["minor"] = format_minor
templates.env.globals["KIND_LABELS"] = {
    TxKind.EXPENSE: "Spent",
    TxKind.INCOME: "Received",
    TxKind.TRANSFER_OUT: "Moved",
    TxKind.TRANSFER_IN: "Moved",
    TxKind.ADJUSTMENT: "Reconciled",
}

SWATCHES = ("#2dd4bf", "#6b8afd", "#a78bfa", "#d9a944", "#e5767e", "#64748b")
templates.env.globals["SWATCHES"] = SWATCHES

STYLES_VERSION = "9"
APP_JS_VERSION = "8"
templates.env.globals["STYLES_VERSION"] = STYLES_VERSION
templates.env.globals["APP_JS_VERSION"] = APP_JS_VERSION
EARLY_HINTS_LINK = (
    f"</styles.css?v={STYLES_VERSION}>; rel=preload; as=style, "
    f"</htmx.min.js>; rel=preload; as=script, "
    f"</app.js?v={APP_JS_VERSION}>; rel=preload; as=script"
)

# Pre-compile all HTML templates at import time so deploy memory snapshot keeps bytecode
for _tpl in templates.env.list_templates(extensions=("html",)):
    templates.env.get_template(_tpl)

CHECKBOX_ON = "on"
MUTATING_METHODS = frozenset(
    {
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
    }
)
DEFAULT_PILL_CURRENCIES = (
    "USD",
    "EUR",
    "KZT",
    "RUB",
)
ALLOC_COLORS = (
    "#2dd4bf",
    "#6b8afd",
    "#8b9bb0",
    "#6d7580",
    "#3a414c",
)


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "testserver"})


def _resolve_email(request: Request, config: Config) -> str | None:
    if config.environment == Environment.LOCAL:
        if request.headers.get("cf-ray"):
            return None
        return config.dev_user_email
    email = request.headers.get("cf-access-authenticated-user-email", "").strip()
    return email or None


async def require_pocket(
    repo: Repository,
    pocket_id: str,
    workspace_id: str,
    *,
    active_only: bool = False,
) -> Pocket:
    pocket = await repo.get_pocket(pocket_id, workspace_id)
    if pocket is None:
        raise NotFound("Pocket")
    if active_only and pocket.is_archived:
        raise DomainValidationError("pocket_id", "Pocket is archived")
    return pocket


async def _require_category(
    repo: Repository,
    category_id: str | None,
    workspace_id: str,
) -> str | None:
    if not category_id:
        return None
    categories = await repo.list_categories(workspace_id)
    if not any(c["id"] == category_id for c in categories):
        raise DomainValidationError("category_id", "Unknown category")
    return category_id


async def _require_tag_ids(
    repo: Repository,
    tag_ids: list[str],
    workspace_id: str,
) -> list[str]:
    if not tag_ids:
        return []
    tags = await repo.list_tags(workspace_id)
    known = {t["id"] for t in tags}
    unknown = [t for t in tag_ids if t not in known]
    if unknown:
        raise DomainValidationError("tag_ids", "Unknown tag")
    return tag_ids


def get_config(request: Request) -> Config:
    config = getattr(request.app.state, "config", None)
    if config is not None:
        return config
    return Config.from_env(request.scope["env"])


def get_repo(request: Request) -> Repository:
    repo = getattr(request.app.state, "repo", None)
    if repo is not None:
        return repo
    return D1Repository(request.scope["env"].DB)


def safe_urlsplit(raw: str) -> SplitResult | None:
    try:
        return urlsplit(raw)
    except ValueError:
        return None


def _normalize_origin(scheme: str, netloc: str) -> str:
    s = scheme.lower()
    host = netloc.lower()
    if s == "https" and host.endswith(":443"):
        host = host[:-4]
    elif s == "http" and host.endswith(":80"):
        host = host[:-3]
    return f"{s}://{host}"


def require_same_origin(request: Request) -> None:
    if request.method not in MUTATING_METHODS:
        return
    raw_origin = request.headers.get("origin", "")
    parts = safe_urlsplit(raw_origin) if raw_origin else None
    if not parts:
        referer = request.headers.get("referer", "")
        parts = safe_urlsplit(referer) if referer else None
    if parts is not None and parts.scheme and parts.netloc:
        origin = _normalize_origin(parts.scheme, parts.netloc)
        origin_host = (parts.hostname or "").lower()
    else:
        origin = ""
        origin_host = ""
    if not origin:
        raise HTTPException(
            status_code=403,
            detail="Missing Origin header",
        )
    config = get_config(request)
    if (
        config.environment == Environment.LOCAL
        and not request.headers.get("cf-ray")
        and origin_host in LOCAL_HOSTS
    ):
        return
    if config.environment == Environment.LOCAL:
        fwd_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        fwd_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        expected = _normalize_origin(
            fwd_proto or request.url.scheme,
            fwd_host or request.url.netloc,
        )
    else:
        expected = _normalize_origin(request.url.scheme, request.url.netloc)
    if origin != expected:
        raise HTTPException(
            status_code=403,
            detail="Cross-origin request rejected",
        )


async def require_user(request: Request) -> tuple[User, Workspace]:
    config = get_config(request)
    email = _resolve_email(request, config)
    if not email:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized",
        )
    repo = get_repo(request)
    pair = await repo.get_user_and_workspace_by_email(email)
    if pair is None:
        return await repo.provision_user(email)
    return pair


def invalidate_request_cache(request: Request, *keys: str) -> None:
    targets = keys or ("cards", "archived_cards", "pocket_currencies", "fx_table", "fx_meta")
    for key in targets:
        if hasattr(request.state, key):
            delattr(request.state, key)


def seed_dashboard_state(request: Request, snap: dict) -> None:
    request.state.cards = snap["cards"]
    request.state.archived_cards = snap["archived_cards"]
    request.state.fx_table = FxRateTable(snap["fx_rates"])
    request.state.fx_meta = snap["fx_meta"]


def month_bounds(month: str) -> tuple[str, str]:
    year, mon = month.split("-")
    last = calendar.monthrange(int(year), int(mon))[1]
    return f"{month}-01", f"{month}-{last:02d}"


def month_bounds_for_today(user: User) -> tuple[str, str]:
    today = datetime.now(ZoneInfo(user.timezone)).date()
    return month_bounds(today.strftime("%Y-%m"))


async def cards_for(request: Request, repo: Repository, workspace_id: str) -> list:
    cards = getattr(request.state, "cards", _UNSET)
    if cards is _UNSET:
        cards = await repo.list_cards_with_pockets(workspace_id)
        request.state.cards = cards
    return cards


async def archived_cards_for(request: Request, repo: Repository, workspace_id: str) -> list:
    cards = getattr(request.state, "archived_cards", _UNSET)
    if cards is _UNSET:
        cards = await repo.list_archived_cards(workspace_id)
        request.state.archived_cards = cards
    return cards


async def pocket_currencies_for(request: Request, repo: Repository, workspace_id: str) -> list[str]:
    cards = getattr(request.state, "cards", _UNSET)
    if cards is not _UNSET:
        return sorted({p.currency for card in cards for p in card.pockets if not p.is_archived})
    currencies = getattr(request.state, "pocket_currencies", _UNSET)
    if currencies is _UNSET:
        currencies = await repo.list_pocket_currencies(workspace_id)
        request.state.pocket_currencies = currencies
    return currencies


async def fx_meta_for(request: Request, repo: Repository) -> dict | None:
    meta = getattr(request.state, "fx_meta", _UNSET)
    if meta is _UNSET:
        meta = await repo.latest_fx_meta()
        request.state.fx_meta = meta
    return meta


def currency_pills(user: User, extra: Iterable[str] = ()) -> list[str]:
    codes = list(DEFAULT_PILL_CURRENCIES)
    for code in extra:
        if code not in codes:
            codes.append(code)
    if user.display_currency not in codes:
        codes.insert(0, user.display_currency)
    return codes


def today_str(user: User) -> str:
    return datetime.now(ZoneInfo(user.timezone)).strftime("%Y-%m-%d")


def month_str(user: User) -> str:
    return datetime.now(ZoneInfo(user.timezone)).strftime("%Y-%m")


def parse_tx_date(raw: str, user: User) -> str:
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        raise DomainValidationError("tx_date", "Date must be YYYY-MM-DD") from None
    return parsed.isoformat()


def hx_headers(**events: object) -> dict[str, str]:
    if not events:
        return {}
    return {"HX-Trigger": json.dumps(events)}


async def render_template(
    request: Request,
    name: str,
    context: dict,
    status_code: int = 200,
) -> HTMLResponse:
    """Render template synchronously with private HTML cache headers."""

    render_ctx = {**context, "request": request}
    if not name.startswith("partials/") and "nav_vapid_public_key" not in render_ctx:
        config = getattr(request.app.state, "config", None)
        if config is None and "env" in request.scope:
            config = Config.from_env(request.scope["env"])
        vapid = (
            parse_vapid_config(
                config.vapid_public_key,
                config.vapid_private_key,
                config.vapid_subject,
            )
            if config is not None
            else None
        )
        render_ctx["nav_vapid_public_key"] = vapid.public_key if vapid is not None else ""
    template = templates.env.get_template(name)
    html = template.render(render_ctx)
    headers = {
        "Cache-Control": "private, no-store",
        "Vary": "HX-Request, HX-Boosted",
    }
    if (
        status_code == 200
        and not name.startswith("partials/")
        and request.method == "GET"
        and not request.headers.get("hx-request")
    ):
        headers["Link"] = EARLY_HINTS_LINK
    return HTMLResponse(
        html,
        status_code=status_code,
        headers=headers,
    )


async def error_response(
    request: Request,
    message: str,
    status_code: int = 422,
) -> HTMLResponse:
    return await render_template(
        request,
        "partials/form_error.html",
        {"message": message},
        status_code=status_code,
    )


def merge_transfer_rows(rows: list[dict]) -> list[dict]:
    pairs: dict[str, dict[str, dict]] = {}
    for row in rows:
        group = row["transfer_group_id"]
        if group and row["kind"] in (TxKind.TRANSFER_OUT, TxKind.TRANSFER_IN):
            pairs.setdefault(
                group,
                {},
            )[row["kind"]] = row
    merged: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        group = row["transfer_group_id"]
        if group and row["kind"] in (TxKind.TRANSFER_OUT, TxKind.TRANSFER_IN):
            if group in seen:
                continue
            seen.add(group)
            pair = pairs[group]
            out = pair.get(TxKind.TRANSFER_OUT, row)
            incoming = pair.get(TxKind.TRANSFER_IN)
            merged.append(
                {
                    **out,
                    "dest_card_name": incoming["card_name"] if incoming else None,
                    "in_amount_minor": incoming["amount_minor"] if incoming else None,
                    "in_currency": incoming["currency"] if incoming else None,
                }
            )
        else:
            merged.append(row)
    return merged


def build_card_summaries(cards: list, pocket_views: dict[str, dict]) -> dict[str, dict]:
    summaries: dict[str, dict] = {}
    for card in cards:
        active_pockets = [p for p in card.pockets if not p.is_archived]
        archived_pockets = [p for p in card.pockets if p.is_archived]
        total = 0
        unavailable = False
        funded_count = 0
        for pocket in active_pockets:
            if pocket.balance_minor > 0:
                funded_count += 1
            view = pocket_views.get(pocket.id)
            if view is None or view.get("unavailable") or view.get("amount_minor") is None:
                unavailable = True
            else:
                total += view["amount_minor"]
        summaries[card.id] = {
            "total_minor": None if unavailable else total,
            "unavailable": unavailable,
            "active_pockets": active_pockets,
            "archived_pockets": archived_pockets,
            "active_count": len(active_pockets),
            "funded_count": funded_count,
            "archived_count": len(archived_pockets),
        }
    return summaries


async def cards_fragment(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
) -> HTMLResponse:
    cards = await cards_for(request, repo, workspace.id)
    archived_cards = await archived_cards_for(request, repo, workspace.id)
    table = await rate_table_for(request, repo)
    today = datetime.now(ZoneInfo(user.timezone)).date()
    pocket_views: dict[str, dict] = {}
    for card in cards:
        for pocket in card.pockets:
            pocket_views[pocket.id] = await converted_view(
                pocket.balance_minor, pocket.currency, user.display_currency, today, table
            )
    return await render_template(
        request,
        "partials/cards_section.html",
        {
            "cards": cards,
            "archived_cards": archived_cards,
            "pocket_views": pocket_views,
            "card_summaries": build_card_summaries(cards, pocket_views),
            "display_currency": user.display_currency,
            "oob": True,
        },
    )


async def recent_fragment(
    request: Request,
    repo: Repository,
    workspace: Workspace,
    user: User,
    *,
    rows: list[dict] | None = None,
) -> HTMLResponse:
    if rows is None:
        rows = await repo.recent_transactions(workspace.id, 10)
    merged = merge_transfer_rows(rows)
    table = await rate_table_for(request, repo)
    converted = await convert_tx_rows(merged, user.display_currency, table)
    return await render_template(
        request,
        "partials/recent_activity.html",
        {
            "recent": merged,
            "converted": converted,
            "display_currency": user.display_currency,
            "oob": True,
        },
    )


async def rate_table_for(request: Request, repo: Repository) -> FxRateTable:
    table = getattr(request.state, "fx_table", None)
    if table is None:
        table = FxRateTable(await repo.all_fx_rates())
        request.state.fx_table = table
    return table


async def convert_tx_rows(
    rows: list[dict],
    display_currency: str,
    table: FxRateTable,
) -> dict[str, dict]:
    converted: dict[str, dict] = {}
    for row in rows:
        converted[row["id"]] = await converted_view(
            row["amount_minor"],
            row["currency"],
            display_currency,
            date.fromisoformat(row["tx_date"]),
            table,
        )
    return converted


async def converted_view(
    amount_minor: int,
    source_currency: str,
    target_currency: str,
    on_date: date,
    table: FxRateTable,
) -> dict:
    result = await convert_minor(
        amount_minor,
        source_currency,
        target_currency,
        on_date,
        table,
    )
    return {
        "amount_minor": result.amount_minor,
        "estimated": result.is_estimated,
        "unavailable": result.is_unavailable,
    }


async def month_totals_view(
    repo: Repository,
    workspace_id: str,
    date_from: str,
    date_to: str,
    display_currency: str,
    table: FxRateTable,
    *,
    rows: list[dict] | None = None,
) -> dict:
    """Spent/Received in display currency, each row converted by its own tx_date."""

    if rows is None:
        rows = await repo.month_rows(workspace_id, date_from, date_to)
    spent = 0
    received = 0
    unavailable = False
    for row in rows:
        view = await converted_view(
            row["amount_minor"],
            row["currency"],
            display_currency,
            date.fromisoformat(row["tx_date"]),
            table,
        )
        if view["unavailable"]:
            unavailable = True
            continue
        if row["kind"] == TxKind.EXPENSE:
            spent += view["amount_minor"]
        else:
            received += view["amount_minor"]
    return {
        "spent_minor": spent,
        "received_minor": received,
        "unavailable": unavailable,
    }


def parse_name(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        raise DomainValidationError("name", "Name is required")
    if len(raw) > 60:
        raise DomainValidationError("name", "Name must be 60 characters or fewer")
    return raw


def parse_short_text(raw: str, field: str, max_len: int) -> str:
    raw = raw.strip()
    if len(raw) > max_len:
        raise DomainValidationError(field, f"Must be {max_len} characters or fewer")
    return raw


def parse_color(raw: str) -> str:
    raw = raw.strip()
    if (
        not raw.startswith("#")
        or len(raw) != 7
        or not all(c in "0123456789abcdefABCDEF" for c in raw[1:])
    ):
        raise DomainValidationError("color_hex", "Color must be a hex value like #38bdf8")
    return raw.lower()


def parse_timezone(raw: str) -> str:
    raw = raw.strip()
    try:
        ZoneInfo(raw)
    except Exception:
        raise DomainValidationError("timezone", "Unknown timezone") from None
    return raw


TIMEZONE_CHOICES = (
    "UTC",
    "Asia/Almaty",
    "Asia/Tbilisi",
    "Asia/Tokyo",
    "Europe/Berlin",
    "Europe/London",
    "Europe/Moscow",
    "America/New_York",
)


async def burn_view(
    repo: Repository,
    workspace: Workspace,
    table: FxRateTable,
    display_currency: str,
    today: date,
    *,
    items: list | None = None,
) -> dict:
    """Normalized monthly burn in display currency plus variable item count."""

    if items is None:
        items = await repo.list_recurring_items(workspace.id, include_tags=False)
    by_currency: dict[str, int] = {}
    variable_count = 0
    for item in items:
        if not item.is_active:
            continue
        if item.billing_amount_minor == 0:
            variable_count += 1
            continue
        monthly = normalized_monthly_minor(
            item.billing_amount_minor, item.interval_unit, item.interval_count
        )
        by_currency[item.billing_currency] = by_currency.get(item.billing_currency, 0) + monthly
    burn = 0
    unavailable = False
    for currency, amount in by_currency.items():
        view = await converted_view(
            amount,
            currency,
            display_currency,
            today,
            table,
        )
        if view["unavailable"]:
            unavailable = True
        else:
            burn += view["amount_minor"]
    return (
        {
            "amount_minor": None,
            "unavailable": True,
            "variable_count": variable_count,
            "by_currency": by_currency,
        }
        if unavailable
        else {
            "amount_minor": burn,
            "unavailable": False,
            "variable_count": variable_count,
            "by_currency": by_currency,
        }
    )


def _compute_allocation(by_currency: dict[str, int], total: int) -> list[dict]:
    if total <= 0 or not by_currency:
        return []
    ordered = sorted(by_currency.items(), key=lambda item: item[1], reverse=True)
    buckets = ordered[:4]
    other = sum(val for _, val in ordered[4:])
    if other > 0:
        buckets.append(("Other", other))
    entries = []
    pct_sum = 0
    for idx, (label, amount) in enumerate(buckets):
        pct = round(amount * 100 / total)
        if pct == 0 and amount > 0:
            pct = 1
        pct_sum += pct
        entries.append(
            {
                "label": label,
                "pct": pct,
                "color": ALLOC_COLORS[idx % len(ALLOC_COLORS)],
            }
        )
    if entries and pct_sum != 100:
        entries[0]["pct"] = max(1, entries[0]["pct"] + (100 - pct_sum))
    return entries


async def hero_view(
    repo: Repository,
    user: User,
    workspace: Workspace,
    cards: list,
    table: FxRateTable,
    today: date,
    *,
    month_rows: list[dict] | None = None,
    recurring_items: list | None = None,
) -> dict:
    """Display-currency hero totals and per-pocket conversion views."""

    display = user.display_currency
    pocket_views: dict[str, dict] = {}
    by_currency: dict[str, int] = {}
    total = 0
    total_unavailable = False
    for card in cards:
        for pocket in card.pockets:
            view = await converted_view(
                pocket.balance_minor, pocket.currency, display, today, table
            )
            pocket_views[pocket.id] = view
            if card.include_in_total and not pocket.is_archived:
                if view["unavailable"]:
                    total_unavailable = True
                else:
                    amt = view["amount_minor"]
                    total += amt
                    if amt > 0:
                        by_currency[pocket.currency] = by_currency.get(pocket.currency, 0) + amt
    hero_total = (
        {"amount_minor": None, "unavailable": True}
        if total_unavailable
        else {
            "amount_minor": total,
            "unavailable": False,
        }
    )
    allocation = [] if total_unavailable else _compute_allocation(by_currency, total)
    month = today.strftime("%Y-%m")
    date_to = f"{month}-{calendar.monthrange(today.year, today.month)[1]:02d}"
    totals = await month_totals_view(
        repo,
        workspace.id,
        f"{month}-01",
        date_to,
        display,
        table,
        rows=month_rows,
    )
    burn = await burn_view(
        repo,
        workspace,
        table,
        display,
        today,
        items=recurring_items,
    )
    return {
        "hero_total": hero_total,
        "pocket_views": pocket_views,
        "totals": totals,
        "burn": burn,
        "allocation": allocation,
        "month_label": f"{calendar.month_name[today.month]} {today.year}",
        "currency_pills": currency_pills(
            user,
            {p.currency for card in cards for p in card.pockets if not p.is_archived},
        ),
    }


async def rail_context(
    repo: Repository,
    user: User,
    workspace: Workspace,
    cards: list | None = None,
    *,
    pocket_currencies: Iterable[str] | None = None,
    fx_meta: object = _UNSET,
    request: Request | None = None,
) -> dict:
    if pocket_currencies is not None:
        currencies = pocket_currencies
    elif cards is not None:
        currencies = {p.currency for card in cards for p in card.pockets if not p.is_archived}
    elif request is not None:
        currencies = await pocket_currencies_for(request, repo, workspace.id)
    else:
        loaded_cards = await repo.list_cards_with_pockets(workspace.id)
        currencies = {
            p.currency for card in loaded_cards for p in card.pockets if not p.is_archived
        }
    if fx_meta is _UNSET:
        resolved_meta = (
            await fx_meta_for(request, repo) if request is not None else await repo.latest_fx_meta()
        )
    else:
        resolved_meta = fx_meta
    return {
        "rail_currencies": currency_pills(user, currencies),
        "rail_fx_meta": resolved_meta,
    }


async def rail_currencies_fragment(
    request: Request,
    repo: Repository,
    user: User,
    workspace: Workspace,
) -> HTMLResponse:
    ctx = await rail_context(repo, user, workspace, request=request)
    desktop = await render_template(
        request,
        "partials/nav_currency_pills.html",
        {
            "user": user,
            **ctx,
            "oob": True,
        },
    )
    mobile = await render_template(
        request,
        "partials/mobile_currency_select.html",
        {
            "user": user,
            **ctx,
            "oob": True,
        },
    )
    return await combined_response(desktop, mobile, events={})


async def hero_fragment(
    request: Request,
    repo: Repository,
    user: User,
    workspace: Workspace,
    *,
    month_rows: list[dict] | None = None,
    recurring_items: list | None = None,
) -> HTMLResponse:
    cards = await cards_for(request, repo, workspace.id)
    table = await rate_table_for(request, repo)
    today = datetime.now(ZoneInfo(user.timezone)).date()
    view = await hero_view(
        repo,
        user,
        workspace,
        cards,
        table,
        today,
        month_rows=month_rows,
        recurring_items=recurring_items,
    )
    return await render_template(
        request,
        "partials/hero.html",
        {
            "user": user,
            "hero": view,
            "cards": cards,
            "oob": True,
        },
    )


async def combined_response(*fragments: HTMLResponse, events: dict[str, object]) -> HTMLResponse:
    parts = [await f if isawaitable(f) else f for f in fragments]
    body = b"".join(fragment.body for fragment in parts)
    return HTMLResponse(
        body,
        headers={
            "Cache-Control": "private, no-store",
            "Vary": "HX-Request, HX-Boosted",
            **hx_headers(**events),
        },
    )
