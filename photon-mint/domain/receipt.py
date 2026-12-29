import email.policy
import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta
from email.header import decode_header, make_header
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from domain.models import (
    Card,
    DomainValidationError,
    parse_major_to_minor,
    validate_currency_code,
)

MAX_RAW_EMAIL_BYTES = 5_242_880
MAX_ATTACHMENT_BYTES = 4_194_304
MAX_ATTACHMENTS = 3
MAX_PROMPT_CHARS = 8000
MIN_IMAGE_BYTES = 512
MIN_CID_IMAGE_BYTES = 10_240
MAX_ALLOWED_SENDERS = 10
MIN_RECEIPT_DATE = date(2000, 1, 1)

_ALLOWED_MIME_TYPES = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
    }
)
_CID_RE = re.compile(r'cid:([^"\'\s>]+)', re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_DIGIT_RE = re.compile(r"\d")
_EMAIL_ADDR_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
_CURRENCY_ALIASES: dict[str, str] = {
    "RUR": "RUB",
    "RUB": "RUB",
    "\u20bd": "RUB",
    "\u0420\u0423\u0411": "RUB",
    "\u0420\u0423\u0411.": "RUB",
    "\u0420.": "RUB",
    "\u0420\u0423\u0411\u041b\u0415\u0419": "RUB",
    "\u0420\u0423\u0411\u041b\u042f": "RUB",
    "KZT": "KZT",
    "\u20b8": "KZT",
    "\u0422\u0413": "KZT",
    "\u0422\u0413.": "KZT",
    "\u0422\u0415\u041d\u0413\u0415": "KZT",
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "\u20ac": "EUR",
    "EUR": "EUR",
    "\u00a3": "GBP",
    "GBP": "GBP",
    "\u00a5": "JPY",
    "JPY": "JPY",
    "\u20be": "GEL",
    "\u041b\u0410\u0420\u0418": "GEL",
    "GEL": "GEL",
    "\u20ba": "TRY",
    "TRY": "TRY",
    "\u0421\u0423\u041c": "UZS",
    "UZS": "UZS",
}
_VALID_CONFIDENCE = frozenset({"high", "medium", "low"})
_VALID_RECEIPT_KINDS = frozenset({"expense", "income"})
_SENDER_SPLIT_RE = re.compile(r"[\n,]+")


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in ("script", "style"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        return " ".join(self._chunks)


def _strip_html(html: str) -> str:
    parser = _HtmlTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.get_text()


def _decode_part_text(part: object) -> str:
    payload = part.get_payload(decode=True)
    if not payload:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _pair_set(row: dict) -> set[tuple[int, str]]:
    pairs: set[tuple[int, str]] = set()
    for amt_key, ccy_key in (
        ("amount_minor", "currency"),
        ("original_amount_minor", "original_currency"),
    ):
        amt = row.get(amt_key)
        ccy = row.get(ccy_key)
        if amt is None or amt == 0 or not ccy:
            continue
        pairs.add((int(amt), str(ccy).strip().upper()))
    return pairs


def _is_edge_currency_char(text: str, idx: int) -> bool:
    ch = text[idx]
    if ch.isdigit() or ch == ",":
        return False
    if ch == ".":
        return idx > 0 and text[idx - 1].isalpha()
    return True


class ParsedAttachment(BaseModel):
    filename: str
    mime_type: str
    data: bytes
    is_html_cid: bool = False


class ParsedEmail(BaseModel):
    message_id: str
    sender: str
    subject: str
    body_text: str
    email_date: datetime | None = None
    attachments: list[ParsedAttachment] = []


class ExtractedReceipt(BaseModel):
    is_receipt: bool
    kind: str = "expense"
    merchant: str = ""
    amount_minor: int = 0
    currency: str = ""
    tx_date: str | None = None
    matched_card_id: str | None = None
    matched_category_id: str | None = None
    card_hint_found: str = ""
    confidence: str = "low"
    reason: str = ""


class WorkspaceReceiptContext(BaseModel):
    cards: list[dict]
    categories: list[dict]


class ResolvedReceipt(BaseModel):
    pocket_id: str
    pocket_currency: str
    card_name: str
    category_id: str | None
    needs_fx: bool


def parse_inbox_token(recipient: str, expected_domain: str | None = None) -> str | None:
    """Extract lowercase inbox token from rcpt-<token>@domain recipient."""

    _, addr = parseaddr(recipient)
    parts = addr.strip().lower().split("@")
    if len(parts) != 2:
        return None
    local, domain = parts
    if not local.startswith("rcpt-"):
        return None
    token = local.removeprefix("rcpt-")
    if not token:
        return None
    if expected_domain is not None and domain != expected_domain.strip().lower():
        return None
    return token


def parse_allowed_senders_json(raw: str) -> list[str]:
    """Parse JSON list of allowed senders, returning empty list on error."""

    try:
        loaded = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(loaded, list):
        return []
    result: list[str] = []
    for item in loaded:
        if isinstance(item, str):
            cleaned = item.strip().lower()
            if cleaned:
                result.append(cleaned)
    return result


def validate_allowed_senders(raw_text: str) -> list[str]:
    """Split, normalize, dedupe, and validate sender email list."""

    seen: set[str] = set()
    senders: list[str] = []
    for part in _SENDER_SPLIT_RE.split(raw_text):
        addr = part.strip().lower()
        if not addr:
            continue
        if len(addr) > 254 or not _EMAIL_ADDR_RE.match(addr):
            raise DomainValidationError("allowed_senders", f"Invalid email: {addr}")
        if addr not in seen:
            seen.add(addr)
            senders.append(addr)
    if len(senders) > MAX_ALLOWED_SENDERS:
        raise DomainValidationError(
            "allowed_senders",
            f"Too many allowed senders (max {MAX_ALLOWED_SENDERS})",
        )
    return senders


def is_allowed_sender(sender: str, owner_email: str, allowed_senders: list[str]) -> bool:
    """Return True if sender matches owner or allowlist."""

    _, addr = parseaddr(sender)
    normalized = addr.strip().lower()
    if not normalized:
        return False
    allowed = {s.strip().lower() for s in allowed_senders if s.strip()}
    allowed.add(owner_email.strip().lower())
    return normalized in allowed


def decode_mime_header(raw: str) -> str:
    """Decode RFC 2047 MIME header with raw fallback."""

    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception:
        return raw.strip()


def parse_raw_email(raw: bytes) -> ParsedEmail:
    """Parse raw RFC 822 email bytes into text body and filtered attachments."""

    msg = BytesParser(policy=email.policy.default).parsebytes(raw)

    raw_message_id = decode_mime_header(str(msg.get("Message-ID", "")))
    from_hdr = decode_mime_header(str(msg.get("From", "")))
    subject = decode_mime_header(str(msg.get("Subject", "")))
    date_hdr = str(msg.get("Date", "")).strip()

    email_date: datetime | None = None
    if date_hdr:
        try:
            email_date = parsedate_to_datetime(date_hdr)
        except (TypeError, ValueError, IndexError):
            email_date = None

    plain_parts: list[str] = []
    html_parts: list[str] = []
    html_cids: set[str] = set()
    candidates: list[tuple[str, str, bytes, str]] = []

    for part in msg.walk():
        mime = part.get_content_type().lower()
        if mime.startswith("multipart/"):
            continue

        disposition = (part.get_content_disposition() or "").lower()
        if mime == "text/html" and disposition != "attachment":
            html_text = _decode_part_text(part)
            html_parts.append(html_text)
            for match in _CID_RE.findall(html_text):
                html_cids.add(match.strip("<>").strip().lower())
            continue

        if mime == "text/plain" and disposition != "attachment":
            plain_parts.append(_decode_part_text(part))
            continue

        data = part.get_payload(decode=True)
        if not data or len(data) > MAX_ATTACHMENT_BYTES:
            continue

        filename = decode_mime_header(part.get_filename() or "")
        if mime == "image/jpg":
            mime = "image/jpeg"
        elif mime == "application/octet-stream" and (
            filename.lower().endswith(".pdf") or data.startswith(b"%PDF-")
        ):
            mime = "application/pdf"

        if mime not in _ALLOWED_MIME_TYPES:
            continue

        content_id = str(part.get("Content-ID", "")).strip("<>").strip().lower()
        candidates.append((filename, mime, data, content_id))

    raw_attachments: list[tuple[tuple[bool, bool, int], ParsedAttachment]] = []
    for filename, mime, data, content_id in candidates:
        is_cid = False
        if mime.startswith("image/"):
            is_cid = bool(content_id and content_id in html_cids)
            if len(data) < MIN_IMAGE_BYTES:
                continue
            if is_cid and len(data) < MIN_CID_IMAGE_BYTES:
                continue

        attachment = ParsedAttachment(
            filename=filename,
            mime_type=mime,
            data=data,
            is_html_cid=is_cid,
        )
        sort_key = (mime == "application/pdf", not is_cid, len(data))
        raw_attachments.append((sort_key, attachment))

    plain_text = _WHITESPACE_RE.sub(" ", "\n".join(plain_parts)).strip()
    html_text = (
        _WHITESPACE_RE.sub(" ", "\n".join(_strip_html(html) for html in html_parts)).strip()
        if html_parts
        else ""
    )
    if plain_text and html_text:
        if not _DIGIT_RE.search(plain_text) and _DIGIT_RE.search(html_text):
            body_text = html_text
        else:
            body_text = plain_text
    else:
        body_text = plain_text or html_text

    raw_attachments.sort(key=lambda item: item[0], reverse=True)
    attachments = [item[1] for item in raw_attachments[:MAX_ATTACHMENTS]]

    if raw_message_id:
        message_id = raw_message_id
    else:
        body_hash = hashlib.sha256(body_text.encode("utf-8")).hexdigest()
        att_hashes = sorted(
            f"{att.mime_type}:{hashlib.sha256(att.data).hexdigest()}" for att in attachments
        )
        digest_input = "|".join([date_hdr, from_hdr, subject, body_hash, *att_hashes]).encode(
            "utf-8"
        )
        message_id = hashlib.sha256(digest_input).hexdigest()

    return ParsedEmail(
        message_id=message_id,
        sender=from_hdr,
        subject=subject,
        body_text=body_text,
        email_date=email_date,
        attachments=attachments,
    )


def normalize_currency(raw: str) -> str:
    """Map currency symbols or aliases to validated 3-letter ISO code."""

    cleaned = raw.strip().upper()
    mapped = _CURRENCY_ALIASES.get(cleaned, cleaned)
    return validate_currency_code(mapped)


def clean_amount_str(raw: str) -> str:
    """Strip edge currency text and symbols, reject letters between digits."""

    if len(raw) > 64:
        raise DomainValidationError("amount", "Invalid amount format")
    start = 0
    end = len(raw)
    while start < end and _is_edge_currency_char(raw, start):
        start += 1
    while end > start and _is_edge_currency_char(raw, end - 1):
        end -= 1
    text = raw[start:end]
    if any(ch.isalpha() for ch in text):
        raise DomainValidationError("amount", "Invalid amount format")
    text = _WHITESPACE_RE.sub("", text)
    return text.rstrip(".,")


def parse_ai_receipt_payload(data: dict) -> ExtractedReceipt:
    """Validate and normalize AI receipt extraction payload."""

    if not isinstance(data, dict) or not isinstance(data.get("is_receipt"), bool):
        raise DomainValidationError("receipt", "Payload requires boolean is_receipt")

    raw_confidence = str(data.get("confidence", "low")).strip().lower()
    confidence = raw_confidence if raw_confidence in _VALID_CONFIDENCE else "low"
    reason = str(data.get("reason", "") or "").strip()[:300]

    if data["is_receipt"] is False:
        return ExtractedReceipt(
            is_receipt=False,
            confidence=confidence,
            reason=reason,
        )

    kind = str(data.get("kind", "expense")).strip().lower()
    if kind not in _VALID_RECEIPT_KINDS:
        raise DomainValidationError("kind", f"Invalid receipt kind: {kind}")

    currency = normalize_currency(str(data.get("currency", "")))
    amount_str = clean_amount_str(str(data.get("amount", "")))
    amount_minor = parse_major_to_minor(amount_str, currency)
    if amount_minor <= 0:
        raise DomainValidationError("amount", "Receipt amount must be positive")

    merchant = str(data.get("merchant", "") or "").strip()[:120]
    tx_date = _optional_str(data.get("tx_date"))
    matched_card_id = _optional_str(data.get("matched_card_id"))
    matched_category_id = _optional_str(data.get("matched_category_id"))
    card_hint_found = str(data.get("card_hint_found", "") or "").strip()[:60]

    return ExtractedReceipt(
        is_receipt=True,
        kind=kind,
        merchant=merchant,
        amount_minor=amount_minor,
        currency=currency,
        tx_date=tx_date,
        matched_card_id=matched_card_id,
        matched_category_id=matched_category_id,
        card_hint_found=card_hint_found,
        confidence=confidence,
        reason=reason,
    )


def resolve_tx_date(
    extracted_date: str | None,
    email_dt: datetime | None,
    owner_tz: str,
    ws_today: date,
) -> str:
    """Choose tx date within 7 days ahead, falling back to email date then today."""

    max_date = ws_today + timedelta(days=7)
    if extracted_date:
        try:
            parsed = date.fromisoformat(extracted_date.strip())
        except ValueError:
            parsed = None
        if parsed is not None and MIN_RECEIPT_DATE <= parsed <= max_date:
            return parsed.isoformat()

    if email_dt is not None:
        aware = email_dt if email_dt.tzinfo is not None else email_dt.replace(tzinfo=UTC)
        try:
            tz = ZoneInfo(owner_tz)
        except Exception:
            tz = UTC
        local_date = aware.astimezone(tz).date()
        if MIN_RECEIPT_DATE <= local_date <= max_date:
            return local_date.isoformat()

    return ws_today.isoformat()


def resolve_receipt_targets(
    extracted: ExtractedReceipt,
    cards: list[Card],
    categories: list[dict],
) -> ResolvedReceipt | None:
    """Resolve destination pocket, card name, category, and FX flag."""

    active_cards = []
    for card in cards:
        if card.is_archived:
            continue
        active_pockets = [pocket for pocket in card.pockets if not pocket.is_archived]
        if active_pockets:
            active_cards.append((card, active_pockets))

    if not active_cards:
        return None

    category_id: str | None = None
    if extracted.matched_category_id:
        for cat in categories:
            if cat.get("id") == extracted.matched_category_id and cat.get("kind") in (
                extracted.kind,
                "both",
            ):
                category_id = extracted.matched_category_id
                break

    matched_entry = None
    if extracted.matched_card_id:
        for card, pockets in active_cards:
            if card.id == extracted.matched_card_id:
                matched_entry = (card, pockets)
                break

    if matched_entry is None:
        hint = extracted.card_hint_found.strip().lower()
        if len(hint) >= 2:
            matches = [
                (card, pockets)
                for card, pockets in active_cards
                if hint in card.match_hints.lower()
                or hint in card.name.lower()
                or hint in card.institution.lower()
            ]
            if len(matches) == 1:
                matched_entry = matches[0]

    if matched_entry is not None:
        card, pockets = matched_entry
        for pocket in pockets:
            if pocket.currency.upper() == extracted.currency.upper():
                return ResolvedReceipt(
                    pocket_id=pocket.id,
                    pocket_currency=pocket.currency,
                    card_name=card.name,
                    category_id=category_id,
                    needs_fx=False,
                )
        first = pockets[0]
        return ResolvedReceipt(
            pocket_id=first.id,
            pocket_currency=first.currency,
            card_name=card.name,
            category_id=category_id,
            needs_fx=True,
        )

    for card, pockets in active_cards:
        for pocket in pockets:
            if pocket.currency.upper() == extracted.currency.upper():
                return ResolvedReceipt(
                    pocket_id=pocket.id,
                    pocket_currency=pocket.currency,
                    card_name=card.name,
                    category_id=category_id,
                    needs_fx=False,
                )

    fallback_card, fallback_pockets = active_cards[0]
    fallback_pocket = fallback_pockets[0]
    return ResolvedReceipt(
        pocket_id=fallback_pocket.id,
        pocket_currency=fallback_pocket.currency,
        card_name=fallback_card.name,
        category_id=category_id,
        needs_fx=True,
    )


def find_soft_duplicates(
    pending_rows: list[dict],
    candidate_rows: list[dict],
) -> dict[str, str]:
    """Flag pending email rows matching candidate kind, amount/currency, and +/-2d date."""

    index: dict[tuple[str, int, str], list[tuple[dict, date]]] = {}
    for cand in candidate_rows:
        pairs = _pair_set(cand)
        if not pairs:
            continue
        cand_date = date.fromisoformat(cand["tx_date"])
        kind = cand["kind"]
        for amt, ccy in pairs:
            index.setdefault((kind, amt, ccy), []).append((cand, cand_date))

    matches: dict[str, str] = {}
    for row in pending_rows:
        if row.get("source") != "email":
            continue
        row_pairs = _pair_set(row)
        if not row_pairs:
            continue
        row_date = date.fromisoformat(row["tx_date"])
        kind = row["kind"]
        for amt, ccy in row_pairs:
            found = False
            for cand, cand_date in index.get((kind, amt, ccy), ()):
                if cand["id"] == row["id"]:
                    continue
                if abs((row_date - cand_date).days) <= 2:
                    label = cand.get("note") or "Transaction"
                    source = cand.get("source", "web")
                    matches[row["id"]] = f"{label} ({source})"
                    found = True
                    break
            if found:
                break
    return matches
