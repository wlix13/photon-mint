from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

from domain.models import decimals

PIVOT_CURRENCY = "USD"


@dataclass(frozen=True)
class ConversionResult:
    amount_minor: int | None
    rate_date: date | None
    is_estimated: bool
    is_unavailable: bool


class FxRateProvider(Protocol):
    async def fetch_rates(self, target_date: date) -> dict[str, float]: ...


class RateLookup(Protocol):
    async def exact_rate(
        self,
        currency: str,
        on_date: date,
    ) -> float | None: ...

    async def latest_rate_at_or_before(
        self,
        currency: str,
        on_date: date,
    ) -> tuple[float, date] | None: ...

    async def earliest_rate(self, currency: str) -> tuple[float, date] | None: ...


async def _resolve_rate(
    currency: str,
    on_date: date,
    rate_lookup: RateLookup,
) -> tuple[(float, date, bool)] | None:
    if currency == PIVOT_CURRENCY:
        return (
            1.0,
            on_date,
            False,
        )
    exact = await rate_lookup.exact_rate(currency, on_date)
    if exact is not None:
        return (
            exact,
            on_date,
            False,
        )
    prior = await rate_lookup.latest_rate_at_or_before(currency, on_date)
    if prior is not None:
        return (
            prior[0],
            prior[1],
            False,
        )
    earliest = await rate_lookup.earliest_rate(currency)
    if earliest is not None:
        return (
            earliest[0],
            earliest[1],
            True,
        )
    return None


def _trim_decimals(formatted: str) -> str:
    int_part, dot, frac_part = formatted.partition(".")
    if not dot:
        return formatted
    trimmed = frac_part.rstrip("0")
    if len(trimmed) < 2:
        trimmed = frac_part[:2]
    return f"{int_part}.{trimmed}"


def compute_cross_rate(source_per_usd: float, target_per_usd: float) -> Decimal:
    """Compute target units per 1 source unit via USD pivot."""
    if source_per_usd <= 0 or target_per_usd <= 0:
        raise ValueError("FX rates must be positive")
    return Decimal(str(target_per_usd)) / Decimal(str(source_per_usd))


def format_fx_rate(rate: Decimal) -> str:
    """Format FX rate with precision scaled to magnitude."""
    if rate >= Decimal("100"):
        q = rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"{q:,.2f}"
    if rate >= Decimal("1"):
        q = rate.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        return _trim_decimals(f"{q:,.4f}")
    q = rate.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    if q == 0 and rate > 0:
        return f"{rate:.8f}".rstrip("0")
    return _trim_decimals(f"{q:,.6f}")


async def convert_minor(
    amount_minor: int,
    source_currency: str,
    target_currency: str,
    on_date: date,
    rate_lookup: RateLookup,
) -> ConversionResult:
    if source_currency == target_currency:
        return ConversionResult(
            amount_minor,
            on_date,
            False,
            False,
        )

    source = await _resolve_rate(source_currency, on_date, rate_lookup)
    target = await _resolve_rate(target_currency, on_date, rate_lookup)
    if source is None or target is None:
        return ConversionResult(
            None,
            None,
            False,
            True,
        )

    (
        source_rate,
        source_date,
        source_estimated,
    ) = source
    (
        target_rate,
        target_date,
        target_estimated,
    ) = target

    source_major = Decimal(amount_minor) / (Decimal(10) ** decimals(source_currency))
    cross = compute_cross_rate(source_rate, target_rate)
    target_major = source_major * cross
    quantized = target_major.quantize(
        Decimal(1).scaleb(-decimals(target_currency)), rounding=ROUND_HALF_UP
    )
    if source_currency == PIVOT_CURRENCY:
        effective_date = target_date
    elif target_currency == PIVOT_CURRENCY:
        effective_date = source_date
    else:
        effective_date = min(source_date, target_date)

    return ConversionResult(
        int(quantized.scaleb(decimals(target_currency))),
        effective_date,
        source_estimated or target_estimated,
        False,
    )
