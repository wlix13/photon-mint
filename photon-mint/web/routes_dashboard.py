import calendar
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from domain.models import User, Workspace
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from infra.fx_table import FxRateTable
from infra.repository import Repository

from web.deps import (
    build_card_summaries,
    convert_tx_rows,
    get_repo,
    hero_view,
    merge_transfer_rows,
    rail_context,
    render_template,
    require_user,
)
from web.routes_inbox import build_inbox_context

router = APIRouter()


@router.get("/health")
async def health(repo: Annotated[Repository, Depends(get_repo)]) -> JSONResponse:
    if not await repo.health():
        return JSONResponse(
            {"status": "error"},
            status_code=503,
        )
    return JSONResponse({"status": "ok"})


@router.get(
    "/",
    response_class=HTMLResponse,
)
async def dashboard(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    today = datetime.now(ZoneInfo(user.timezone)).date()
    month = today.strftime("%Y-%m")
    date_to = f"{month}-{calendar.monthrange(today.year, today.month)[1]:02d}"
    snap = await repo.load_dashboard_snapshot(workspace.id, f"{month}-01", date_to, 10)
    cards = snap["cards"]
    table = FxRateTable(snap["fx_rates"])
    request.state.cards = cards
    request.state.archived_cards = snap["archived_cards"]
    request.state.fx_table = table
    request.state.fx_meta = snap["fx_meta"]
    hero = await hero_view(
        repo,
        user,
        workspace,
        cards,
        table,
        today,
        month_rows=snap["month_rows"],
        recurring_items=snap["recurring_items"],
    )

    pending = snap["pending"]
    inbox_ctx = await build_inbox_context(
        request,
        repo,
        workspace,
        pending=pending,
        categories=snap["categories"],
        cards=cards,
    )
    merged = merge_transfer_rows(snap["recent"])
    converted = await convert_tx_rows(merged, user.display_currency, table)

    return await render_template(
        request,
        "dashboard.html",
        {
            "user": user,
            "hero": hero,
            "cards": cards,
            "archived_cards": snap["archived_cards"],
            "pocket_views": hero["pocket_views"],
            "card_summaries": build_card_summaries(cards, hero["pocket_views"]),
            "display_currency": user.display_currency,
            "recent": merged,
            "converted": converted,
            "pending": pending,
            "categories": inbox_ctx["categories"],
            "archived_categories_by_id": inbox_ctx["archived_categories_by_id"],
            "possible_duplicates": inbox_ctx["possible_duplicates"],
            "month_label": hero["month_label"],
            **(await rail_context(repo, user, workspace, cards, fx_meta=snap["fx_meta"])),
        },
    )
