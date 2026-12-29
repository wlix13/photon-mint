from datetime import UTC, date, datetime
from email.message import EmailMessage

import pytest
from domain.models import Card, DomainValidationError, Pocket
from domain.receipt import (
    MAX_ALLOWED_SENDERS,
    MAX_ATTACHMENT_BYTES,
    MIN_CID_IMAGE_BYTES,
    MIN_IMAGE_BYTES,
    ExtractedReceipt,
    find_soft_duplicates,
    is_allowed_sender,
    parse_ai_receipt_payload,
    parse_inbox_token,
    parse_raw_email,
    resolve_receipt_targets,
    resolve_tx_date,
    validate_allowed_senders,
)

pytestmark = pytest.mark.unit


def _make_card(
    card_id: str,
    name: str,
    pockets: list[Pocket],
    *,
    institution: str = "Bank",
    match_hints: str = "",
    is_archived: bool = False,
) -> Card:
    return Card(
        id=card_id,
        workspace_id="ws1",
        name=name,
        institution=institution,
        color_hex="#000000",
        include_in_total=True,
        sort_order=0,
        is_archived=is_archived,
        match_hints=match_hints,
        pockets=pockets,
    )


def _make_pocket(
    pocket_id: str,
    card_id: str,
    currency: str,
    *,
    is_archived: bool = False,
) -> Pocket:
    return Pocket(
        id=pocket_id,
        card_id=card_id,
        currency=currency,
        opening_balance_minor=0,
        is_archived=is_archived,
        balance_minor=0,
    )


@pytest.mark.parametrize(
    ("recipient", "domain", "expected"),
    [
        ("rcpt-AbC123@receipts.example.com", None, "abc123"),
        ("Receipts <RCPT-token99@Example.COM>", "example.com", "token99"),
        ("rcpt-abc@wrong.com", "example.com", None),
        ("rcpt-@example.com", None, None),
        ("other-abc@example.com", None, None),
        ("not-an-email", None, None),
    ],
)
def test_parse_inbox_token(recipient: str, domain: str | None, expected: str | None):
    assert parse_inbox_token(recipient, expected_domain=domain) == expected


def test_validate_and_check_allowed_senders():
    parsed = validate_allowed_senders("Alice@Example.com, bob@example.com\nalice@example.com\n")
    assert parsed == ["alice@example.com", "bob@example.com"]

    assert is_allowed_sender("Owner <owner@example.com>", "owner@example.com", parsed)
    assert is_allowed_sender("alice@example.com", "owner@example.com", parsed)
    assert not is_allowed_sender("mallory@example.com", "owner@example.com", parsed)

    too_many = "\n".join(f"u{i}@example.com" for i in range(MAX_ALLOWED_SENDERS + 1))
    with pytest.raises(DomainValidationError):
        validate_allowed_senders(too_many)

    with pytest.raises(DomainValidationError):
        validate_allowed_senders("bad-address")
    with pytest.raises(DomainValidationError):
        validate_allowed_senders("Alice <alice@example.com>")


def test_parse_raw_email_body_and_fallback_id():
    msg = EmailMessage()
    msg["From"] = "Shop <shop@example.com>"
    msg["Subject"] = "Order 42"
    msg["Date"] = "Mon, 01 Dec 2025 10:00:00 +0000"
    msg.set_content("Plain   body\ntext")
    msg.add_alternative("<html><body>HTML body</body></html>", subtype="html")
    parsed = parse_raw_email(msg.as_bytes())
    assert parsed.body_text == "Plain body text"
    assert len(parsed.message_id) == 64
    assert parsed.email_date == datetime(2025, 12, 1, 10, 0, tzinfo=UTC)

    html_msg = EmailMessage()
    html_msg["Message-ID"] = "<msg-123@example.com>"
    html_msg["From"] = "shop@example.com"
    html_msg["Subject"] = "Receipt"
    html_msg.set_content("View this receipt in HTML")
    html_msg.add_alternative(
        "<html><head><style>.x{color:red}</style></head>"
        "<body><script>alert(1)</script><p>Total  25.00 USD</p></body></html>",
        subtype="html",
    )
    html_parsed = parse_raw_email(html_msg.as_bytes())
    assert html_parsed.message_id == "<msg-123@example.com>"
    assert html_parsed.body_text == "Total 25.00 USD"

    def build(body: str, attachment: bytes, received: str | None = None) -> bytes:
        item = EmailMessage()
        if received:
            item["Received"] = received
        item["From"] = "shop@example.com"
        item["Subject"] = "Order"
        item["Date"] = "Mon, 01 Dec 2025 10:00:00 +0000"
        item.set_content(body)
        item.add_attachment(attachment, maintype="application", subtype="pdf", filename="r.pdf")
        return item.as_bytes()

    base = parse_raw_email(build("Paid 10.00 USD", b"%PDF-1.4 one"))
    redelivered = parse_raw_email(
        build("Paid 10.00 USD", b"%PDF-1.4 one", received="from mx.example.com by relay")
    )
    diff_body = parse_raw_email(build("Paid 20.00 USD", b"%PDF-1.4 one"))
    diff_att = parse_raw_email(build("Paid 10.00 USD", b"%PDF-1.4 two"))
    assert base.message_id == redelivered.message_id
    assert base.message_id != diff_body.message_id
    assert base.message_id != diff_att.message_id


def test_parse_raw_email_filters_attachments_and_prioritizes_pdf():
    msg = EmailMessage()
    msg["Message-ID"] = "<att-1@example.com>"
    msg["From"] = "shop@example.com"
    msg["Subject"] = "Files"
    msg.set_content("See attached")
    msg.add_alternative(
        '<html><body><img src="cid:logo1@example.com"></body></html>',
        subtype="html",
    )

    html_part = msg.get_payload()[1]
    html_part.add_related(
        b"x" * (MIN_CID_IMAGE_BYTES - 100),
        maintype="image",
        subtype="png",
        cid="<logo1@example.com>",
        filename="logo.png",
    )
    msg.add_attachment(
        b"i" * (MIN_IMAGE_BYTES + 1024),
        maintype="image",
        subtype="png",
        disposition="inline",
        filename="screenshot.png",
    )
    msg.add_attachment(
        b"s" * (MIN_IMAGE_BYTES + 2048),
        maintype="image",
        subtype="jpeg",
        filename="photo.jpg",
    )
    msg.add_attachment(
        b"%PDF-1.4 receipt",
        maintype="application",
        subtype="octet-stream",
        filename="receipt.pdf",
    )
    msg.add_attachment(
        b"z" * (MAX_ATTACHMENT_BYTES + 1),
        maintype="application",
        subtype="pdf",
        filename="huge.pdf",
    )

    parsed = parse_raw_email(msg.as_bytes())
    assert [att.filename for att in parsed.attachments] == [
        "receipt.pdf",
        "photo.jpg",
        "screenshot.png",
    ]
    assert parsed.attachments[0].mime_type == "application/pdf"
    assert parsed.attachments[1].mime_type == "image/jpeg"


def test_parse_ai_receipt_payload():
    expense = parse_ai_receipt_payload(
        {
            "is_receipt": True,
            "kind": "expense",
            "merchant": "Cafe",
            "amount": "1 500 \u0440\u0443\u0431.",
            "currency": "\u20bd",
            "tx_date": "2025-12-01",
            "matched_card_id": "",
            "confidence": "HIGH",
        }
    )
    assert (expense.is_receipt, expense.amount_minor, expense.currency) == (True, 150000, "RUB")
    assert (expense.matched_card_id, expense.confidence) == (None, "high")

    alias_case = parse_ai_receipt_payload(
        {"is_receipt": True, "amount": "us$ 500.25", "currency": "us$"}
    )
    assert (alias_case.amount_minor, alias_case.currency) == (50025, "USD")

    non_receipt = parse_ai_receipt_payload({"is_receipt": False, "reason": "Newsletter"})
    assert (non_receipt.is_receipt, non_receipt.reason) == (False, "Newsletter")

    for bad_amount in ("0", "12abc34", "12 \u0440\u0443\u0431 34"):
        with pytest.raises(DomainValidationError):
            parse_ai_receipt_payload({"is_receipt": True, "amount": bad_amount, "currency": "USD"})


@pytest.mark.parametrize(
    ("extracted", "email_dt", "tz", "expected"),
    [
        ("2025-12-05", None, "UTC", "2025-12-05"),
        ("0001-01-01", None, "UTC", "2025-12-10"),
        ("2025-12-25", datetime(2025, 12, 9, 23, 30), "Asia/Almaty", "2025-12-10"),
        ("2025-12-25", None, "UTC", "2025-12-10"),
        (None, datetime(2025, 12, 9, 12, 0, tzinfo=UTC), "Invalid/Zone", "2025-12-09"),
    ],
)
def test_resolve_tx_date(extracted: str | None, email_dt: datetime | None, tz: str, expected: str):
    assert resolve_tx_date(extracted, email_dt, tz, date(2025, 12, 10)) == expected


def test_resolve_receipt_targets():
    usd_p, eur_p = _make_pocket("p_usd", "c1", "USD"), _make_pocket("p_eur", "c1", "EUR")
    kzt_p = _make_pocket("p_kzt", "c2", "KZT")
    cards = [
        _make_card("c1", "Main Visa", [usd_p, eur_p], match_hints="4242"),
        _make_card("c2", "Kaspi Gold", [kzt_p], match_hints="9999"),
    ]
    cats = [{"id": "cat_food", "kind": "expense"}, {"id": "cat_sal", "kind": "income"}]

    exact = resolve_receipt_targets(
        ExtractedReceipt(
            is_receipt=True,
            kind="expense",
            amount_minor=1000,
            currency="EUR",
            matched_card_id="c1",
            matched_category_id="cat_food",
        ),
        cards,
        cats,
    )
    assert (exact.pocket_id, exact.category_id, exact.needs_fx) == ("p_eur", "cat_food", False)

    cross = resolve_receipt_targets(
        ExtractedReceipt(
            is_receipt=True,
            kind="expense",
            amount_minor=1000,
            currency="GBP",
            matched_card_id="c1",
            matched_category_id="cat_sal",
        ),
        cards,
        cats,
    )
    assert (cross.pocket_id, cross.category_id, cross.needs_fx) == ("p_usd", None, True)

    fallback = resolve_receipt_targets(
        ExtractedReceipt(
            is_receipt=True, kind="expense", amount_minor=1000, currency="KZT", card_hint_found="bk"
        ),
        cards,
        cats,
    )
    assert (fallback.pocket_id, fallback.needs_fx) == ("p_kzt", False)

    archived_only = [_make_card("c3", "Empty", [_make_pocket("p3", "c3", "USD", is_archived=True)])]
    assert (
        resolve_receipt_targets(
            ExtractedReceipt(is_receipt=True, amount_minor=100, currency="USD"), archived_only, cats
        )
        is None
    )


def test_find_soft_duplicates():
    def _row(row_id: str, **kw) -> dict:
        base = {
            "id": row_id,
            "source": "email",
            "kind": "expense",
            "tx_date": "2025-12-10",
            "amount_minor": 1000,
            "currency": "USD",
            "original_amount_minor": None,
            "original_currency": None,
        }
        return base | kw

    pending = [
        _row("r1"),
        _row("r2", amount_minor=0),
        _row(
            "r3",
            amount_minor=50000,
            currency="KZT",
            original_amount_minor=1000,
            original_currency="EUR",
        ),
    ]
    candidates = [
        _row("c1", source="web", tx_date="2025-12-12", note="Coffee"),
        _row("c2", source="web", amount_minor=0, note="Zero"),
        _row("c3", source="web", kind="income", currency="EUR", note="Wrong kind"),
        _row("c4", source="telegram", tx_date="2025-12-09", currency="EUR", note="Book"),
    ]
    assert find_soft_duplicates(pending, candidates) == {
        "r1": "Coffee (web)",
        "r3": "Book (telegram)",
    }
