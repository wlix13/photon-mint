import hashlib
import json
import posixpath
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from app import create_app
from config import Config
from domain.receipt import (
    MAX_RAW_EMAIL_BYTES,
    decode_mime_header,
    is_allowed_sender,
    parse_allowed_senders_json,
    parse_inbox_token,
    parse_raw_email,
)
from infra.ai_extractor import WorkersAiExtractor
from infra.cron import ingest_fx_rates, process_recurring_due, worker_fetch_text
from infra.d1_repo import D1Repository
from infra.notifier import NotificationEvent, build_notifier
from infra.receipt_ingest import ReceiptIngestionService
from workers import WorkerEntrypoint, asgi

app = create_app()

STATIC_EXACT = frozenset(
    {
        "/htmx.min.js",
        "/app.js",
        "/styles.css",
        "/manifest.json",
        "/favicon.ico",
        "/favicon.svg",
        "/sw.js",
    }
)


def _is_static_asset_request(request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    raw_path = unquote(urlsplit(request.url).path)
    normalized = posixpath.normpath(raw_path)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if ".." in raw_path.split("/"):
        return False
    return normalized in STATIC_EXACT or normalized.startswith("/icons/")


def _is_js_null(value) -> bool:
    return value is None or type(value).__name__ == "JsNull"


def _header_str(headers, name: str) -> str:
    if _is_js_null(headers):
        return ""
    val = headers.get(name)
    if _is_js_null(val):
        return ""
    return str(val).strip()


def _header_meta(headers, sender: str) -> tuple[str, str]:
    msg_id = _header_str(headers, "message-id")
    subject = decode_mime_header(_header_str(headers, "subject"))
    date_hdr = _header_str(headers, "date")
    if not msg_id:
        msg_id = hashlib.sha256(f"{date_hdr}|{sender}|{subject}".encode()).hexdigest()
    return msg_id, subject


async def _notify_safely(
    notifier,
    workspace_id: str,
    event: NotificationEvent,
) -> None:
    try:
        await notifier.notify(workspace_id, event)
    except Exception as exc:
        print(
            json.dumps(
                {
                    "event": "email_notify_error",
                    "workspace_id": workspace_id,
                    "error": str(exc),
                }
            )
        )


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        js_request = getattr(request, "js_object", request)
        if _is_static_asset_request(request):
            return await self.env.ASSETS.fetch(js_request)
        return await asgi.fetch(
            app,
            request,
            self.env,
            self.ctx,
        )

    async def scheduled(self, controller, *args):
        repo = D1Repository(self.env.DB)
        config = Config.from_env(self.env)
        notifier = build_notifier(repo, config)
        fetch_text = worker_fetch_text()
        try:
            fx_count = await ingest_fx_rates(
                repo,
                datetime.now(UTC).date(),
                fetch_text,
                config.allrates_api_key,
            )
        except Exception as exc:
            print(json.dumps({"event": "cron_fx_error", "error": str(exc)}))
            fx_count = 0
        try:
            recurring_stats = await process_recurring_due(
                repo,
                fetch_text,
                notifier=notifier,
            )
        except Exception as exc:
            print(json.dumps({"event": "cron_recurring_fatal", "error": str(exc)}))
            raise
        print(
            json.dumps(
                {
                    "event": "cron_done",
                    "fx_count": fx_count,
                    "recurring": recurring_stats,
                }
            )
        )

    async def email(self, message, *args):
        try:
            await self._handle_email(message)
        except Exception as exc:
            print(json.dumps({"event": "email_handler_error", "error": str(exc)}))
            raise

    async def _handle_email(self, message) -> None:
        sender = str(getattr(message, "from", "") or "").strip().lower()
        recipient = str(getattr(message, "to", "") or "").strip().lower()
        config = Config.from_env(self.env)
        token = parse_inbox_token(recipient, config.email_domain)
        if not token:
            print(json.dumps({"event": "email_unknown_token", "to": recipient}))
            return

        repo = D1Repository(self.env.DB)
        pair = await repo.get_user_and_workspace_by_inbox_token(token)
        if pair is None:
            print(json.dumps({"event": "email_unknown_token", "to": recipient}))
            return
        user, workspace = pair

        allowed = parse_allowed_senders_json(workspace.allowed_senders_json)
        if not is_allowed_sender(sender, user.email, allowed):
            print(
                json.dumps(
                    {
                        "event": "email_unauthorized_sender",
                        "workspace_id": workspace.id,
                        "sender": sender,
                    }
                )
            )
            return

        notifier = build_notifier(repo, config)
        headers = getattr(message, "headers", None)
        parsed = None
        try:
            raw_size = getattr(message, "rawSize", None)
            if not _is_js_null(raw_size) and int(raw_size) > MAX_RAW_EMAIL_BYTES:
                msg_id, subject = _header_meta(headers, sender)
                reason = "Email exceeds 5 MB limit"
                if await repo.record_processed_email(
                    workspace.id,
                    msg_id,
                    sender,
                    subject,
                    "failed",
                    reason,
                ):
                    await _notify_safely(
                        notifier,
                        workspace.id,
                        NotificationEvent(
                            kind="receipt_failed",
                            title="Receipt email too large",
                            body=f"{subject or 'Email'}: {reason}",
                            url="/settings#email-receipts",
                            tag="receipt-failed",
                        ),
                    )
                return

            import js

            raw_bytes = (await js.Response.new(message.raw).arrayBuffer()).to_bytes()
            if len(raw_bytes) > MAX_RAW_EMAIL_BYTES:
                msg_id, subject = _header_meta(headers, sender)
                reason = "Email exceeds 5 MB limit"
                if await repo.record_processed_email(
                    workspace.id,
                    msg_id,
                    sender,
                    subject,
                    "failed",
                    reason,
                ):
                    await _notify_safely(
                        notifier,
                        workspace.id,
                        NotificationEvent(
                            kind="receipt_failed",
                            title="Receipt email too large",
                            body=f"{subject or 'Email'}: {reason}",
                            url="/settings#email-receipts",
                            tag="receipt-failed",
                        ),
                    )
                return

            parsed = parse_raw_email(raw_bytes)
            ai = getattr(self.env, "AI", None)
            if not ai:
                reason = "Workers AI binding is not configured"
                if await repo.record_processed_email(
                    workspace.id,
                    parsed.message_id,
                    parsed.sender or sender,
                    parsed.subject,
                    "failed",
                    reason,
                ):
                    await _notify_safely(
                        notifier,
                        workspace.id,
                        NotificationEvent(
                            kind="receipt_failed",
                            title="Receipt parsing unavailable",
                            body=reason,
                            url="/settings#email-receipts",
                            tag="receipt-failed",
                        ),
                    )
                return

            service = ReceiptIngestionService(
                repo,
                WorkersAiExtractor(
                    ai,
                    config.ai_receipt_model,
                    gateway_id=config.ai_gateway_id,
                ),
                notifier,
                worker_fetch_text(),
            )
            outcome = await service.ingest(parsed, user, workspace)
            print(
                json.dumps(
                    {
                        "event": "email_processed",
                        "workspace_id": workspace.id,
                        "outcome": outcome,
                    }
                )
            )
        except Exception as exc:
            msg_id, subject = (
                (parsed.message_id, parsed.subject)
                if parsed is not None
                else _header_meta(headers, sender)
            )
            err_sender = parsed.sender if parsed is not None and parsed.sender else sender
            reason = f"Processing error: {exc}"[:300]
            try:
                recorded = await repo.record_processed_email(
                    workspace.id,
                    msg_id,
                    err_sender,
                    subject,
                    "failed",
                    reason,
                )
            except Exception as inner_exc:
                print(
                    json.dumps(
                        {
                            "event": "email_failure_record_error",
                            "workspace_id": workspace.id,
                            "error": str(inner_exc),
                        }
                    )
                )
                raise exc from inner_exc
            if recorded:
                await _notify_safely(
                    notifier,
                    workspace.id,
                    NotificationEvent(
                        kind="receipt_failed",
                        title="Receipt parsing failed",
                        body=f"{subject or 'Email'}: {reason}",
                        url="/settings#email-receipts",
                        tag="receipt-failed",
                    ),
                )
            print(
                json.dumps(
                    {
                        "event": "email_handler_error",
                        "workspace_id": workspace.id,
                        "error": str(exc),
                    }
                )
            )
