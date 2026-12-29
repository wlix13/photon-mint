import sqlite3

import pytest
from domain.receipt import ParsedEmail, WorkspaceReceiptContext
from infra.ai_extractor import normalize_ai_response
from infra.notifier import NotificationEvent
from infra.receipt_ingest import ReceiptIngestionService
from infra.sqlite_repo import SqliteRepository

from .db_helpers import apply_migrations

pytestmark = pytest.mark.integration


class FakeExtractor:
    def __init__(self, payload=None, exc: Exception | None = None):
        self.payload = payload
        self.exc = exc
        self.calls = 0

    async def extract(self, parsed: ParsedEmail, ctx: WorkspaceReceiptContext) -> dict:
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return self.payload


class RecordingNotifier:
    def __init__(self, delivered: bool = True):
        self.delivered = delivered
        self.events: list[tuple[str, NotificationEvent]] = []

    async def notify(self, workspace_id: str, event: NotificationEvent) -> bool:
        self.events.append((workspace_id, event))
        return self.delivered


@pytest.fixture
async def world():
    conn = sqlite3.connect(":memory:")
    apply_migrations(conn)
    repo = SqliteRepository(conn)
    user, ws = await repo.provision_user("owner@example.com")
    card = await repo.create_card(
        ws.id,
        "Freedom KZ",
        "Freedom Bank",
        "#38bdf8",
        True,
        [("KZT", 100_000_00)],
        match_hints="4321, Freedom",
    )
    return repo, user, ws, card


def _sample_email(message_id: str = "<msg-1@example.com>", subject: str = "Hetzner invoice"):
    return ParsedEmail(
        message_id=message_id,
        sender="billing@hetzner.com",
        subject=subject,
        body_text="Total: 5.49 EUR",
    )


async def test_ingest_valid_receipt_inserts_pending_and_audit(world):
    repo, user, ws, card = world
    notifier = RecordingNotifier()
    extractor = FakeExtractor(
        {
            "is_receipt": True,
            "kind": "expense",
            "merchant": "Hetzner",
            "amount": "5.49",
            "currency": "EUR",
            "tx_date": "2026-12-20",
            "matched_card_id": card.id,
            "matched_category_id": "",
            "card_hint_found": "4321",
            "confidence": "high",
            "reason": "",
        }
    )
    await repo.upsert_fx_rates(
        [
            ("2026-12-20", "USD", 1.0, "nbk"),
            ("2026-12-20", "EUR", 0.9, "nbk"),
            ("2026-12-20", "KZT", 450.0, "nbk"),
        ]
    )
    service = ReceiptIngestionService(repo, extractor, notifier)
    outcome = await service.ingest(_sample_email(), user, ws)
    assert outcome == "parsed"

    pending = await repo.pending_transactions(ws.id)
    assert len(pending) == 1
    tx = pending[0]
    assert tx["source"] == "email"
    assert tx["status"] == "pending"
    assert tx["currency"] == "KZT"
    assert tx["original_currency"] == "EUR"
    assert tx["original_amount_minor"] == 549
    assert tx["amount_minor"] == 274_500

    pocket = await repo.get_pocket(card.pockets[0].id, ws.id)
    assert pocket.balance_minor == 100_000_00

    second = await service.ingest(_sample_email(), user, ws)
    assert second == "duplicate"
    assert extractor.calls == 1
    assert len(notifier.events) == 1
    assert notifier.events[0][1].kind == "receipt_parsed"

    await repo.skip_pending(tx["id"], ws.id)
    assert await repo.pending_transactions(ws.id) == []
    audit = await repo.get_processed_email(ws.id, "<msg-1@example.com>")
    assert audit is not None
    assert audit["status"] == "parsed"
    assert audit["tx_id"] is None

    ignored_svc = ReceiptIngestionService(
        repo, FakeExtractor({"is_receipt": False, "reason": "Newsletter"}), notifier
    )
    assert await ignored_svc.ingest(_sample_email("<msg-2@example.com>"), user, ws) == "ignored"
    ignored_audit = await repo.get_processed_email(ws.id, "<msg-2@example.com>")
    assert (ignored_audit["status"], ignored_audit["reason"]) == ("ignored", "Newsletter")
    assert notifier.events[-1][1].kind == "receipt_ignored"


async def test_ingest_ai_error_records_failed_and_allows_retry(world):
    repo, user, ws, card = world
    notifier = RecordingNotifier()
    failing = FakeExtractor(exc=RuntimeError("timeout"))
    service = ReceiptIngestionService(repo, failing, notifier)
    email = _sample_email("<msg-3@example.com>")

    assert await service.ingest(email, user, ws) == "failed"
    audit = await repo.get_processed_email(ws.id, "<msg-3@example.com>")
    assert audit["status"] == "failed"
    assert notifier.events[0][1].kind == "receipt_failed"

    ok = FakeExtractor(
        {
            "is_receipt": True,
            "kind": "expense",
            "merchant": "Coffee",
            "amount": "5.00",
            "currency": "USD",
            "tx_date": "2026-12-20",
            "matched_card_id": card.id,
            "matched_category_id": "",
            "card_hint_found": "",
            "confidence": "high",
            "reason": "",
        }
    )
    retry_service = ReceiptIngestionService(repo, ok, notifier)
    assert await retry_service.ingest(email, user, ws) == "parsed"
    audit_after = await repo.get_processed_email(ws.id, "<msg-3@example.com>")
    assert audit_after["status"] == "parsed"
    assert audit_after["tx_id"] is not None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"response": {"is_receipt": True}}, {"is_receipt": True}),
        ({"response": '```json\n{"is_receipt": false}\n```'}, {"is_receipt": False}),
        ({"result": {"response": {"is_receipt": True}}}, {"is_receipt": True}),
        (
            {"choices": [{"message": {"content": '{"is_receipt": true, "merchant": "Shop"}'}}]},
            {"is_receipt": True, "merchant": "Shop"},
        ),
        (
            {
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": '{"is_receipt": true,'},
                                {"type": "text", "text": ' "merchant": "List"}'},
                            ]
                        }
                    }
                ]
            },
            {"is_receipt": True, "merchant": "List"},
        ),
        ({"error": "boom"}, ValueError),
    ],
)
def test_normalize_ai_response_shapes(raw: dict, expected):
    if expected is ValueError:
        with pytest.raises(ValueError, match="boom"):
            normalize_ai_response(raw)
    else:
        assert normalize_ai_response(raw) == expected


def test_assemble_text_reserves_half_budget_for_attachments():
    from domain.receipt import MAX_PROMPT_CHARS
    from infra.ai_extractor import _assemble_text

    marker = "ATTACHMENT_MARKER"
    long_body = "B" * (MAX_PROMPT_CHARS + 500)
    long_att = marker + ("A" * MAX_PROMPT_CHARS)
    parsed = ParsedEmail(
        message_id="<budget-1>",
        sender="a@b.com",
        subject="Invoice",
        body_text=long_body,
    )

    combined = _assemble_text(parsed, [long_att])
    assert len(combined) <= MAX_PROMPT_CHARS
    assert marker in combined
    assert combined.split(marker, 1)[1] == "A" * (MAX_PROMPT_CHARS // 2 - len(marker))

    short_att = "SHORT_ATT"
    combined_short = _assemble_text(parsed, [short_att])
    assert len(combined_short) <= MAX_PROMPT_CHARS
    assert short_att in combined_short
    assert combined_short.count("B") > MAX_PROMPT_CHARS // 2
