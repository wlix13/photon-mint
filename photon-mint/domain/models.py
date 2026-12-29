import re
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel

ZERO_DECIMAL_CURRENCIES = frozenset(
    {
        "JPY",
        "KRW",
    }
)
TWO_DECIMAL_CURRENCIES = frozenset(
    {
        "USD",
        "EUR",
        "KZT",
        "RUB",
        "GBP",
        "AED",
        "TRY",
        "CNY",
        "CHF",
        "GEL",
        "UZS",
    }
)
CURRENCY_DECIMALS: dict[
    (
        str,
        int,
    )
] = {c: 0 for c in ZERO_DECIMAL_CURRENCIES} | {c: 2 for c in TWO_DECIMAL_CURRENCIES}

CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
GROUP_SPLIT_RE = re.compile(r"[.,]")
WHITESPACE_RE = re.compile(r"\s+")
MAX_AMOUNT_DIGITS = 16


def _is_ascii_digits(text: str) -> bool:
    return bool(text) and text.isascii() and text.isdigit()


class TxKind(StrEnum):
    EXPENSE = "expense"
    INCOME = "income"
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"
    ADJUSTMENT = "adjustment"


class TxStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"


class CategoryKind(StrEnum):
    EXPENSE = "expense"
    INCOME = "income"
    BOTH = "both"


class TxSource(StrEnum):
    WEB = "web"
    RECURRING = "recurring"
    EMAIL = "email"
    TELEGRAM = "telegram"


class DomainValidationError(Exception):
    def __init__(
        self,
        field: str,
        message: str,
    ) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def _grouped_digits(text: str) -> str:
    segments = GROUP_SPLIT_RE.split(text)
    if not all(segments):
        raise DomainValidationError(
            "amount",
            f"Malformed amount: {text}",
        )
    for segment in segments:
        if not _is_ascii_digits(segment):
            raise DomainValidationError(
                "amount",
                f"Malformed amount: {text}",
            )
    for segment in segments[1:]:
        if len(segment) != 3:
            raise DomainValidationError(
                "amount",
                f"Malformed amount: {text}",
            )
    if len(segments[0]) > 3:
        raise DomainValidationError(
            "amount",
            f"Malformed amount: {text}",
        )
    return "".join(segments)


def decimals(currency: str) -> int:
    return CURRENCY_DECIMALS.get(currency.strip().upper(), 2)


def validate_currency_code(code: str) -> str:
    code = code.strip().upper()
    if not CURRENCY_RE.match(code):
        raise DomainValidationError(
            "currency",
            f"Invalid currency code: {code}",
        )
    return code


def parse_major_to_minor(raw: str, currency: str) -> int:
    text = WHITESPACE_RE.sub("", raw)
    if not text:
        raise DomainValidationError("amount", "Amount is empty")
    negative = text.startswith("-")
    if negative:
        text = text[1:]
    if not text:
        raise DomainValidationError("amount", "Malformed amount")

    max_decimals = decimals(currency)
    separator_positions = [i for i, ch in enumerate(text) if ch in ".,"]

    if not separator_positions:
        if not _is_ascii_digits(text):
            raise DomainValidationError(
                "amount",
                f"Malformed amount: {raw}",
            )
        if len(text) > MAX_AMOUNT_DIGITS:
            raise DomainValidationError(
                "amount",
                f"Amount too large: {raw}",
            )
        minor = int(text) * (10**max_decimals)
    else:
        last = separator_positions[-1]
        tail = text[last + 1 :]
        if not tail:
            raise DomainValidationError(
                "amount",
                f"Malformed amount: {raw}",
            )
        if len(tail) <= max_decimals:
            head = text[:last]
            if not head:
                raise DomainValidationError(
                    "amount",
                    f"Malformed amount: {raw}",
                )
            if not _is_ascii_digits(tail):
                raise DomainValidationError(
                    "amount",
                    f"Malformed amount: {raw}",
                )
            head_digits = _grouped_digits(head) if GROUP_SPLIT_RE.search(head) else head
            if not _is_ascii_digits(head_digits):
                raise DomainValidationError(
                    "amount",
                    f"Malformed amount: {raw}",
                )
            if len(head_digits) > MAX_AMOUNT_DIGITS:
                raise DomainValidationError(
                    "amount",
                    f"Amount too large: {raw}",
                )
            minor = int(head_digits) * (10**max_decimals) + int(tail.ljust(max_decimals, "0"))
        else:
            whole_digits = _grouped_digits(text)
            if len(whole_digits) > MAX_AMOUNT_DIGITS:
                raise DomainValidationError(
                    "amount",
                    f"Amount too large: {raw}",
                )
            minor = int(whole_digits) * (10**max_decimals)

    return -minor if negative else minor


def format_minor(amount_minor: int, currency: str) -> str:
    return f"{Decimal(amount_minor).scaleb(-decimals(currency)):,f}"


class User(BaseModel):
    id: str
    email: str
    display_currency: str
    timezone: str


class Workspace(BaseModel):
    id: str
    name: str
    owner_user_id: str
    inbox_token: str
    allowed_senders_json: str = "[]"


class Card(BaseModel):
    id: str
    workspace_id: str
    name: str
    institution: str
    color_hex: str
    include_in_total: bool
    sort_order: int
    is_archived: bool
    match_hints: str = ""
    pockets: list["Pocket"] = []


class Pocket(BaseModel):
    id: str
    card_id: str
    currency: str
    opening_balance_minor: int
    is_archived: bool
    balance_minor: int
    card_name: str = ""
    workspace_id: str = ""


class RecurringItem(BaseModel):
    id: str
    workspace_id: str
    pocket_id: str
    category_id: str | None
    name: str
    billing_amount_minor: int
    billing_currency: str
    interval_unit: str
    interval_count: int
    next_due_date: str
    auto_confirm: bool
    is_active: bool
    metadata_json: str
    notify_days_before: int | None = None
    pocket_currency: str = ""
    card_name: str = ""
    tags: list[dict] = []


class Transaction(BaseModel):
    id: str
    workspace_id: str
    pocket_id: str
    category_id: str | None = None
    kind: str
    amount_minor: int
    currency: str
    original_amount_minor: int | None
    original_currency: str | None
    tx_date: str
    transfer_group_id: str | None
    recurring_id: str | None
    note: str
    status: str
    source: str
