from datetime import date
from decimal import Decimal

import pytest
from domain.currency import ConversionResult, compute_cross_rate, convert_minor, format_fx_rate
from domain.models import DomainValidationError, format_minor, parse_major_to_minor


class FakeRateLookup:
    def __init__(
        self,
        exact: dict,
        prior: dict,
        earliest: dict,
    ):
        self.exact = exact
        self.prior = prior
        self.earliest = earliest

    async def exact_rate(
        self,
        currency: str,
        on_date: date,
    ) -> float | None:
        return self.exact.get((currency, on_date))

    async def latest_rate_at_or_before(
        self,
        currency: str,
        on_date: date,
    ):
        return self.prior.get(currency)

    async def earliest_rate(self, currency: str):
        return self.earliest.get(currency)


@pytest.mark.parametrize(
    (
        "raw",
        "currency",
        "expected",
    ),
    [
        (
            "5.49",
            "USD",
            549,
        ),
        (
            "5,49",
            "USD",
            549,
        ),
        (
            "1,420,500.00",
            "KZT",
            142050000,
        ),
        (
            "1420500",
            "KZT",
            142050000,
        ),
        (
            "0.1",
            "USD",
            10,
        ),
        (
            "1500",
            "JPY",
            1500,
        ),
        (
            "1,500",
            "JPY",
            1500,
        ),
        (
            " 12 345.60 ",
            "USD",
            1234560,
        ),
        (
            "1.234",
            "USD",
            123400,
        ),
        (
            "-4.50",
            "USD",
            -450,
        ),
    ],
)
def test_parse_major_to_minor(
    raw,
    currency,
    expected,
):
    assert parse_major_to_minor(raw, currency) == expected


@pytest.mark.parametrize(
    ("raw", "currency"),
    [
        ("", "USD"),
        ("abc", "USD"),
        ("1.2.3", "USD"),
        ("12,34,567", "USD"),
        ("1,5", "JPY"),
        ("1.", "USD"),
        (",49", "USD"),
        ("1,2345", "USD"),
    ],
)
def test_parse_rejects_malformed(raw, currency):
    with pytest.raises(DomainValidationError):
        parse_major_to_minor(raw, currency)


def test_parse_round_trips_format_minor():
    for minor, currency in [
        (142050000, "KZT"),
        (549, "USD"),
        (1234, "JPY"),
        (0, "EUR"),
    ]:
        assert (
            parse_major_to_minor(
                format_minor(minor, currency),
                currency,
            )
            == minor
        )


@pytest.mark.parametrize(
    (
        "minor",
        "currency",
        "expected",
    ),
    [
        (
            142050000,
            "KZT",
            "1,420,500.00",
        ),
        (
            549,
            "USD",
            "5.49",
        ),
        (
            1234,
            "JPY",
            "1,234",
        ),
        (
            -450,
            "USD",
            "-4.50",
        ),
        (
            0,
            "EUR",
            "0.00",
        ),
    ],
)
def test_format_minor(
    minor,
    currency,
    expected,
):
    assert format_minor(minor, currency) == expected


async def test_same_currency_conversion_skips_lookup():
    result = await convert_minor(
        549,
        "USD",
        "USD",
        date(2026, 12, 1),
        FakeRateLookup(
            {},
            {},
            {},
        ),
    )
    assert result == ConversionResult(
        549,
        date(2026, 12, 1),
        False,
        False,
    )


async def test_cross_rate_via_usd_half_up():
    lookup = FakeRateLookup(
        exact={
            (
                "KZT",
                date(2026, 12, 1),
            ): 480.0,
            (
                "JPY",
                date(2026, 12, 1),
            ): 150.0,
        },
        prior={},
        earliest={},
    )
    # 10,000 KZT minor = 100 KZT = 0.2083 USD = 31.25 JPY -> 31 JPY (half-up on 0 decimals)
    result = await convert_minor(
        10_000,
        "KZT",
        "JPY",
        date(2026, 12, 1),
        lookup,
    )
    assert result.amount_minor == 31
    assert result.is_estimated is False
    assert result.is_unavailable is False


async def test_weekend_falls_back_to_latest_prior_rate():
    lookup = FakeRateLookup(
        exact={},
        prior={
            "EUR": (
                0.9,
                date(2026, 12, 10),
            )
        },
        earliest={},
    )
    result = await convert_minor(
        1000,
        "USD",
        "EUR",
        date(2026, 12, 12),
        lookup,
    )
    assert result.amount_minor == 900
    assert result.rate_date == date(2026, 12, 10)
    assert result.is_estimated is False


async def test_backdate_before_earliest_rate_is_estimated():
    lookup = FakeRateLookup(
        exact={},
        prior={},
        earliest={
            "EUR": (
                0.85,
                date(2026, 6, 1),
            )
        },
    )
    result = await convert_minor(
        1000,
        "USD",
        "EUR",
        date(2020, 1, 1),
        lookup,
    )
    assert result.amount_minor == 850
    assert result.is_estimated is True


async def test_unavailable_rate_renders_none():
    result = await convert_minor(
        1000,
        "USD",
        "CHF",
        date(2026, 12, 1),
        FakeRateLookup(
            {},
            {},
            {},
        ),
    )
    assert result.amount_minor is None
    assert result.is_unavailable is True


async def test_convert_to_usd_reports_source_fallback_date():
    lookup = FakeRateLookup(
        exact={},
        prior={
            "EUR": (
                0.9,
                date(2026, 12, 10),
            )
        },
        earliest={},
    )
    result = await convert_minor(
        900,
        "EUR",
        "USD",
        date(2026, 12, 12),
        lookup,
    )
    assert result.amount_minor == 1000
    assert result.rate_date == date(2026, 12, 10)
    assert result.is_estimated is False


def test_parse_rejects_unicode_digits_and_oversized_amounts():
    with pytest.raises(DomainValidationError):
        parse_major_to_minor("1\u00b2", "USD")
    with pytest.raises(DomainValidationError):
        parse_major_to_minor("9" * 25, "USD")


def test_compute_cross_rate():
    assert compute_cross_rate(500.0, 1.0) == Decimal("0.002")
    assert compute_cross_rate(0.8, 480.0) == Decimal("600")
    for src, dst in [(0.0, 1.0), (1.0, 0.0), (-2.0, 1.0)]:
        with pytest.raises(ValueError):
            compute_cross_rate(src, dst)


@pytest.mark.parametrize(
    ("rate", "expected"),
    [
        (Decimal("470.126"), "470.13"),
        (Decimal("1234.5"), "1,234.50"),
        (Decimal("1.0"), "1.00"),
        (Decimal("5.4321"), "5.4321"),
        (Decimal("5.4300"), "5.43"),
        (Decimal("0.900000"), "0.90"),
        (Decimal("0.002127659"), "0.002128"),
        (Decimal("0.00000045"), "0.00000045"),
    ],
)
def test_format_fx_rate(rate, expected):
    assert format_fx_rate(rate) == expected


pytestmark = pytest.mark.unit
