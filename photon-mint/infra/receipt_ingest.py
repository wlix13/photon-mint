import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from domain.currency import convert_minor
from domain.models import DomainValidationError, User, Workspace, format_minor
from domain.receipt import (
    ParsedEmail,
    WorkspaceReceiptContext,
    parse_ai_receipt_payload,
    resolve_receipt_targets,
    resolve_tx_date,
)
from pydantic import ValidationError

from infra.ai_extractor import ReceiptExtractor
from infra.cron import prefetch_missing_rates
from infra.fx_table import FxRateTable
from infra.notifier import NotificationEvent, Notifier


def _log_json(event: str, **fields: object) -> None:
    print(json.dumps({"event": event, **fields}, ensure_ascii=True))


class ReceiptIngestionService:
    """Channel-agnostic receipt extraction, persistence, and push notification."""

    def __init__(
        self,
        repo,
        extractor: ReceiptExtractor,
        notifier: Notifier,
        fetch_text=None,
    ) -> None:
        self.repo = repo
        self.extractor = extractor
        self.notifier = notifier
        self.fetch_text = fetch_text

    async def _fail(
        self,
        workspace: Workspace,
        parsed: ParsedEmail,
        reason: str,
        extracted_json: str = "{}",
    ) -> str:
        short_reason = reason.strip()[:300] or "Receipt parsing failed"
        recorded = await self.repo.record_processed_email(
            workspace.id,
            parsed.message_id,
            parsed.sender,
            parsed.subject,
            "failed",
            short_reason,
            extracted_json,
        )
        if not recorded:
            return "duplicate"
        await self._safe_notify(
            workspace.id,
            NotificationEvent(
                kind="receipt_failed",
                title="Receipt parsing failed",
                body=f"{parsed.subject or 'Email'}: {short_reason}",
                url="/settings#email-receipts",
                tag="receipt-failed",
            ),
        )
        return "failed"

    async def _safe_notify(
        self,
        workspace_id: str,
        event: NotificationEvent,
    ) -> None:
        try:
            await self.notifier.notify(workspace_id, event)
        except Exception as exc:
            _log_json("receipt_notify_error", workspace_id=workspace_id, error=str(exc))

    async def ingest(
        self,
        parsed: ParsedEmail,
        user: User,
        workspace: Workspace,
    ) -> str:
        existing = await self.repo.get_processed_email(workspace.id, parsed.message_id)
        if existing is not None and existing["status"] in ("parsed", "ignored"):
            return "duplicate"

        cards = await self.repo.list_cards_with_pockets(workspace.id)
        categories = await self.repo.list_categories(workspace.id)
        ctx = WorkspaceReceiptContext(
            cards=[
                {
                    "id": c.id,
                    "name": c.name,
                    "institution": c.institution,
                    "match_hints": c.match_hints,
                    "pockets": [p.currency for p in c.pockets if not p.is_archived],
                }
                for c in cards
            ],
            categories=[
                {
                    "id": cat["id"],
                    "name": cat["name"],
                    "kind": cat["kind"],
                }
                for cat in categories
            ],
        )

        try:
            raw_output = await self.extractor.extract(parsed, ctx)
        except Exception as exc:
            _log_json("receipt_ai_error", workspace_id=workspace.id, error=str(exc))
            return await self._fail(workspace, parsed, f"AI error: {exc}")

        try:
            extracted = parse_ai_receipt_payload(raw_output)
        except (DomainValidationError, ValidationError, ValueError) as exc:
            return await self._fail(workspace, parsed, f"Invalid AI output: {exc}")

        extracted_json = json.dumps(extracted.model_dump(), ensure_ascii=False)[:2048]
        if not extracted.is_receipt:
            reason = extracted.reason or "Not a receipt"
            recorded = await self.repo.record_processed_email(
                workspace.id,
                parsed.message_id,
                parsed.sender,
                parsed.subject,
                "ignored",
                reason,
                extracted_json,
            )
            if not recorded:
                return "duplicate"
            await self._safe_notify(
                workspace.id,
                NotificationEvent(
                    kind="receipt_ignored",
                    title="Email ignored",
                    body=f"{parsed.subject or 'Email'}: {reason}",
                    url="/settings#email-receipts",
                    tag="receipt-ignored",
                ),
            )
            return "ignored"

        try:
            owner_tz = ZoneInfo(user.timezone)
            owner_tz_name = user.timezone
        except Exception:
            owner_tz = ZoneInfo("UTC")
            owner_tz_name = "UTC"
        ws_today = datetime.now(owner_tz).date()
        tx_date = resolve_tx_date(extracted.tx_date, parsed.email_date, owner_tz_name, ws_today)

        target = resolve_receipt_targets(extracted, cards, categories)
        if target is None:
            return await self._fail(workspace, parsed, "No active pocket", extracted_json)

        amount_minor = extracted.amount_minor
        original_amount_minor: int | None = None
        original_currency: str | None = None
        if target.needs_fx:
            original_amount_minor = extracted.amount_minor
            original_currency = extracted.currency
            await prefetch_missing_rates(
                self.repo,
                [date.fromisoformat(tx_date)],
                self.fetch_text,
            )
            table = FxRateTable(await self.repo.all_fx_rates())
            converted = await convert_minor(
                extracted.amount_minor,
                extracted.currency,
                target.pocket_currency,
                date.fromisoformat(tx_date),
                table,
            )
            amount_minor = (
                converted.amount_minor
                if not converted.is_unavailable and converted.amount_minor is not None
                else 0
            )

        note = extracted.merchant or parsed.subject[:120] or "Email receipt"
        inserted = await self.repo.record_parsed_receipt(
            workspace_id=workspace.id,
            user_id=user.id,
            pocket_id=target.pocket_id,
            category_id=target.category_id,
            kind=extracted.kind,
            amount_minor=amount_minor,
            original_amount_minor=original_amount_minor,
            original_currency=original_currency,
            tx_date=tx_date,
            note=note,
            message_id=parsed.message_id,
            sender=parsed.sender,
            subject=parsed.subject,
            reason=extracted.reason,
            extracted_json=extracted_json,
        )
        if not inserted:
            after = await self.repo.get_processed_email(workspace.id, parsed.message_id)
            if after is not None and after["status"] in ("parsed", "ignored"):
                return "duplicate"
            return await self._fail(
                workspace,
                parsed,
                "Target pocket unavailable",
                extracted_json,
            )

        formatted = format_minor(extracted.amount_minor, extracted.currency)
        await self._safe_notify(
            workspace.id,
            NotificationEvent(
                kind="receipt_parsed",
                title="New receipt in Needs Attention",
                body=f"{note}: {formatted} {extracted.currency} ({target.card_name})",
                url="/",
                tag="receipt",
            ),
        )
        return "parsed"
