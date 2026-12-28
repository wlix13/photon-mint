import csv
import io
import json
from typing import Annotated

from domain.models import User, Workspace, format_minor
from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from infra.repository import Repository

from web.deps import get_repo, require_user

router = APIRouter()

CSV_FORMULA_PREFIXES = ("=", "+", "-", "@")


def csv_safe(value: str | None) -> str:
    """Neutralize spreadsheet formula injection in free-text CSV cells."""

    if value is None:
        return ""
    if value.startswith(("\t", "\r")) or value.lstrip(" \t\r\n").startswith(CSV_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _csv_chunks(rows: list):
    """Yield CSV row chunks without buffering whole output string."""

    buffer = io.StringIO()
    writer = csv.writer(
        buffer,
        lineterminator="\n",
    )

    def emit() -> str:
        chunk = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return chunk

    writer.writerow(CSV_COLUMNS)
    yield emit()
    for row in rows:
        writer.writerow(
            [
                row["tx_date"],
                row["kind"],
                csv_safe(row["card_name"]),
                csv_safe(row["institution"]),
                row["currency"],
                format_minor(
                    row["amount_minor"],
                    row["currency"],
                ),
                row["original_currency"] or "",
                (
                    format_minor(
                        row["original_amount_minor"],
                        row["original_currency"],
                    )
                    if row["original_amount_minor"] is not None and row["original_currency"]
                    else ""
                ),
                csv_safe(row["category_name"]),
                csv_safe(row["note"]),
                csv_safe(row["source"]),
            ]
        )
        yield emit()


CSV_COLUMNS = (
    "tx_date",
    "kind",
    "card",
    "institution",
    "currency",
    "amount",
    "original_currency",
    "original_amount",
    "category",
    "note",
    "source",
)


@router.get("/export/transactions.csv")
async def export_transactions_csv(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    _user, workspace = user_ws
    rows = await repo.export_rows(workspace.id)
    return StreamingResponse(
        _csv_chunks(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="transactions.csv"'},
    )


@router.get("/export/backup.json")
async def export_backup_json(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    _user, workspace = user_ws
    tables = await repo.backup_tables(workspace.id)
    payload = json.dumps(
        {"version": 1, **tables},
        indent=2,
        ensure_ascii=False,
    )
    return Response(
        payload,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="backup.json"'},
    )
