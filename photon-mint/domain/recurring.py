import calendar
import json
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from urllib.parse import urlsplit

from domain.models import DomainValidationError, RecurringItem


class IntervalUnit(StrEnum):
    MONTH = "month"
    YEAR = "year"


INTERVAL_UNITS = (
    IntervalUnit.MONTH,
    IntervalUnit.YEAR,
)
MAX_CRON_ITERATIONS = 12


def advance_due_date(
    current_due: date,
    interval_unit: str,
    interval_count: int,
) -> date:
    if interval_unit not in INTERVAL_UNITS:
        raise DomainValidationError("interval_unit", "Cadence must be month or year")
    if interval_count < 1:
        raise DomainValidationError("interval_count", "Interval count must be 1 or more")
    if (interval_unit == IntervalUnit.MONTH and interval_count > 120) or (
        interval_unit == IntervalUnit.YEAR and interval_count > 25
    ):
        raise DomainValidationError("interval_count", "Interval too large")
    total_months = interval_count if interval_unit == IntervalUnit.MONTH else interval_count * 12
    month_index = current_due.year * 12 + (current_due.month - 1) + total_months
    year, month = divmod(month_index, 12)
    month += 1
    try:
        day = min(
            current_due.day,
            calendar.monthrange(year, month)[1],
        )
        return date(year, month, day)
    except (ValueError, OverflowError):
        raise DomainValidationError("next_due_date", "Next due date out of range") from None


def normalized_monthly_minor(
    billing_amount_minor: int,
    interval_unit: str,
    interval_count: int,
) -> int:
    if interval_unit not in INTERVAL_UNITS:
        raise DomainValidationError("interval_unit", "Cadence must be month or year")
    if interval_count < 1:
        raise DomainValidationError("interval_count", "Interval count must be 1 or more")
    if billing_amount_minor == 0:
        return 0
    months = interval_count if interval_unit == IntervalUnit.MONTH else interval_count * 12
    return int(
        (Decimal(billing_amount_minor) / Decimal(months)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def validate_recurring_item(
    billing_amount_minor: int,
    billing_currency: str,
    pocket_currency: str,
    auto_confirm: bool,
) -> None:
    if billing_amount_minor < 0:
        raise DomainValidationError("billing_amount", "Billing amount must be zero or more")
    if not auto_confirm:
        return
    if billing_amount_minor == 0:
        raise DomainValidationError("auto_confirm", "Variable items require Prompt mode")
    if billing_currency != pocket_currency:
        raise DomainValidationError("auto_confirm", "Cross-currency items require Prompt mode")


def validate_metadata(metadata: dict) -> str:
    for value in metadata.values():
        if isinstance(
            value,
            (dict, list),
        ):
            raise DomainValidationError("metadata", "Metadata values must be flat")
    try:
        serialized = json.dumps(
            metadata,
            ensure_ascii=False,
            allow_nan=False,
        )
    except ValueError:
        raise DomainValidationError("metadata", "Metadata values must be finite") from None
    if len(serialized.encode("utf-8")) > 2048:
        raise DomainValidationError("metadata", "Metadata must be 2048 bytes or fewer")
    if "manage_url" in metadata:
        manage_url = metadata["manage_url"]
        if manage_url is not None and manage_url != "":
            if not isinstance(manage_url, str):
                raise DomainValidationError(
                    "manage_url", "manage_url must start with http:// or https://"
                )
            if any(ch.isspace() or ord(ch) < 32 for ch in manage_url):
                raise DomainValidationError("manage_url", "manage_url must not contain whitespace")
            parts = urlsplit(manage_url)
            if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
                raise DomainValidationError(
                    "manage_url", "manage_url must start with http:// or https://"
                )
    return serialized


def compute_upcoming_cash_needed(
    items: list[RecurringItem],
    today: date,
    horizon_days: int = 14,
) -> dict[str, int]:
    needed: dict[str, int] = {}
    horizon = today + timedelta(days=horizon_days)
    for item in items:
        if not item.is_active or item.billing_amount_minor <= 0:
            continue
        due = date.fromisoformat(item.next_due_date)
        if today <= due <= horizon:
            currency = item.billing_currency
            needed[currency] = needed.get(currency, 0) + item.billing_amount_minor
    return needed


def cadence_label(interval_unit: str, interval_count: int) -> str:
    if interval_unit == IntervalUnit.YEAR:
        return "Yearly" if interval_count == 1 else f"Every {interval_count} yr"
    return "Monthly" if interval_count == 1 else f"Every {interval_count} mo"
