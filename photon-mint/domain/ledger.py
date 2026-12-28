from dataclasses import dataclass

from domain.models import (
    DomainValidationError,
    Pocket,
    parse_major_to_minor,
    validate_currency_code,
)


@dataclass(frozen=True)
class OriginalAmount:
    amount_minor: int
    currency: str


@dataclass(frozen=True)
class ExpenseCommand:
    pocket_id: str
    amount_minor: int
    currency: str
    original: OriginalAmount | None
    note: str
    tx_date: str
    category_id: str | None


@dataclass(frozen=True)
class IncomeCommand:
    pocket_id: str
    amount_minor: int
    currency: str
    note: str
    tx_date: str
    category_id: str | None


@dataclass(frozen=True)
class TransferCommand:
    source_pocket_id: str
    dest_pocket_id: str
    out_amount_minor: int
    in_amount_minor: int
    source_currency: str
    dest_currency: str
    tx_date: str
    note: str


@dataclass(frozen=True)
class ReconcileCommand:
    pocket_id: str
    target_balance_minor: int
    note: str


def _parse_positive(
    raw: str,
    currency: str,
    field: str = "amount",
) -> int:
    minor = parse_major_to_minor(raw, currency)
    if minor <= 0:
        raise DomainValidationError(field, "Amount must be greater than zero")
    return minor


def _parse_original(
    raw_amount: str | None,
    raw_currency: str | None,
    field: str,
):
    amt = (raw_amount or "").strip()
    cur = (raw_currency or "").strip()
    if not amt and not cur:
        return None
    if not amt or not cur:
        raise DomainValidationError(field, "Original amount and currency must be set together")
    currency = validate_currency_code(cur)
    return OriginalAmount(
        _parse_positive(amt, currency, field),
        currency,
    )


def validate_original_billing(
    pocket: Pocket,
    raw_amount: str | None,
    raw_currency: str | None,
) -> OriginalAmount | None:
    original = _parse_original(raw_amount, raw_currency, "original_amount")
    if original is not None and original.currency == pocket.currency:
        raise DomainValidationError(
            "original_currency", "Original currency must differ from the pocket currency"
        )
    return original


def validate_expense(
    pocket: Pocket,
    raw_amount: str,
    raw_original_amount: str | None = None,
    raw_original_currency: str | None = None,
    tx_date: str = "",
    note: str = "",
    category_id: str | None = None,
) -> ExpenseCommand:
    amount_minor = _parse_positive(raw_amount, pocket.currency)
    original = validate_original_billing(pocket, raw_original_amount, raw_original_currency)
    return ExpenseCommand(
        pocket_id=pocket.id,
        amount_minor=amount_minor,
        currency=pocket.currency,
        original=original,
        note=note,
        tx_date=tx_date,
        category_id=category_id,
    )


def validate_income(
    pocket: Pocket,
    raw_amount: str,
    tx_date: str = "",
    note: str = "",
    category_id: str | None = None,
) -> IncomeCommand:
    amount_minor = _parse_positive(raw_amount, pocket.currency)
    return IncomeCommand(
        pocket_id=pocket.id,
        amount_minor=amount_minor,
        currency=pocket.currency,
        note=note,
        tx_date=tx_date,
        category_id=category_id,
    )


def validate_transfer(
    source: Pocket,
    dest: Pocket,
    raw_out_amount: str,
    raw_in_amount: str,
    tx_date: str = "",
    note: str = "",
) -> TransferCommand:
    if source.id == dest.id:
        raise DomainValidationError("dest_pocket_id", "Source and destination pockets must differ")
    return TransferCommand(
        source_pocket_id=source.id,
        dest_pocket_id=dest.id,
        out_amount_minor=_parse_positive(raw_out_amount, source.currency, "out_amount"),
        in_amount_minor=_parse_positive(raw_in_amount, dest.currency, "in_amount"),
        source_currency=source.currency,
        dest_currency=dest.currency,
        tx_date=tx_date,
        note=note,
    )


def validate_reconcile(
    pocket: Pocket,
    raw_target: str,
    note: str = "",
) -> ReconcileCommand:
    target = parse_major_to_minor(raw_target, pocket.currency)
    if target < 0:
        raise DomainValidationError("target_balance", "Real balance must be zero or more")
    return ReconcileCommand(
        pocket_id=pocket.id,
        target_balance_minor=target,
        note=note,
    )
