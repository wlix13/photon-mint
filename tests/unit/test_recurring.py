from datetime import date

import pytest
from domain.models import DomainValidationError
from domain.recurring import (
    advance_due_date,
    cadence_label,
    compute_upcoming_cash_needed,
    normalized_monthly_minor,
    validate_metadata,
    validate_recurring_item,
)


def _item(
    name,
    currency,
    amount,
    due,
    active=True,
    unit="month",
    count=1,
):
    from domain.models import RecurringItem

    return RecurringItem(
        id=name,
        workspace_id="ws",
        pocket_id="p",
        category_id=None,
        name=name,
        billing_amount_minor=amount,
        billing_currency=currency,
        interval_unit=unit,
        interval_count=count,
        next_due_date=due,
        auto_confirm=False,
        is_active=active,
        metadata_json="{}",
    )


def test_advance_month_clamps_short_months():
    assert advance_due_date(
        date(2026, 1, 31),
        "month",
        1,
    ) == date(2026, 2, 28)
    assert advance_due_date(
        date(2026, 1, 30),
        "month",
        1,
    ) == date(2026, 2, 28)
    assert advance_due_date(
        date(2026, 3, 31),
        "month",
        1,
    ) == date(2026, 4, 30)


def test_advance_month_leap_year():
    assert advance_due_date(
        date(2028, 1, 31),
        "month",
        1,
    ) == date(2028, 2, 29)
    assert advance_due_date(
        date(2028, 2, 29),
        "month",
        12,
    ) == date(2029, 2, 28)


def test_advance_multi_month_and_year():
    assert advance_due_date(
        date(2026, 12, 15),
        "month",
        3,
    ) == date(2027, 3, 15)
    assert advance_due_date(
        date(2026, 12, 15),
        "year",
        1,
    ) == date(2027, 12, 15)
    assert advance_due_date(
        date(2026, 11, 30),
        "year",
        2,
    ) == date(2028, 11, 30)


def test_advance_rejects_bad_cadence():
    with pytest.raises(DomainValidationError):
        advance_due_date(
            date(2026, 1, 1),
            "week",
            1,
        )
    with pytest.raises(DomainValidationError):
        advance_due_date(
            date(2026, 1, 1),
            "month",
            0,
        )


def test_normalized_monthly_half_up():
    assert normalized_monthly_minor(50_00, "month", 1) == 50_00
    assert normalized_monthly_minor(50_00, "year", 1) == 4_17
    assert normalized_monthly_minor(49_99, "year", 1) == 4_17
    assert normalized_monthly_minor(15_00, "month", 3) == 5_00
    assert normalized_monthly_minor(0, "month", 1) == 0


def test_validate_recurring_item_auto_confirm_rules():
    validate_recurring_item(
        10_00,
        "KZT",
        "KZT",
        True,
    )
    with pytest.raises(DomainValidationError):
        validate_recurring_item(
            0,
            "KZT",
            "KZT",
            True,
        )
    with pytest.raises(DomainValidationError):
        validate_recurring_item(
            10_00,
            "EUR",
            "KZT",
            True,
        )
    validate_recurring_item(
        0,
        "EUR",
        "KZT",
        False,
    )
    validate_recurring_item(
        10_00,
        "EUR",
        "KZT",
        False,
    )
    with pytest.raises(DomainValidationError):
        validate_recurring_item(
            -1,
            "KZT",
            "KZT",
            False,
        )


def test_validate_metadata_flat_and_size():
    assert validate_metadata({"provider": "Hetzner"}) == '{"provider": "Hetzner"}'
    with pytest.raises(DomainValidationError):
        validate_metadata({"nested": {"a": 1}})
    with pytest.raises(DomainValidationError):
        validate_metadata({"manage_url": "ftp://example.com"})
    assert validate_metadata({"manage_url": ""}) == '{"manage_url": ""}'
    big = {"k": "v" * 2100}
    with pytest.raises(DomainValidationError):
        validate_metadata(big)


def test_validate_metadata_accepts_http_manage_url():
    serialized = validate_metadata({"manage_url": "https://example.com/billing"})
    assert "https://example.com/billing" in serialized
    assert "HTTPS://" in validate_metadata({"manage_url": "HTTPS://example.com/billing"})
    with pytest.raises(DomainValidationError):
        validate_metadata({"manage_url": "https://"})
    with pytest.raises(DomainValidationError):
        validate_metadata({"manage_url": "https://example.com/\nfoo"})
    with pytest.raises(DomainValidationError):
        validate_metadata({"ratio": float("nan")})


def test_normalized_monthly_rejects_invalid_interval():
    with pytest.raises(DomainValidationError):
        normalized_monthly_minor(10_00, "month", 0)
    with pytest.raises(DomainValidationError):
        normalized_monthly_minor(10_00, "week", 1)


def test_compute_upcoming_cash_needed_groups_by_currency():
    today = date(2026, 12, 12)
    items = [
        _item(
            "a",
            "EUR",
            16_47,
            "2026-12-20",
        ),
        _item(
            "b",
            "EUR",
            1_00,
            "2026-12-25",
        ),
        _item(
            "c",
            "USD",
            14_20,
            "2026-12-26",
        ),
        _item(
            "d",
            "USD",
            99_00,
            "2026-12-27",
        ),
        _item(
            "var",
            "USD",
            0,
            "2026-12-20",
        ),
        _item(
            "off",
            "USD",
            5_00,
            "2026-12-20",
            active=False,
        ),
        _item(
            "past",
            "USD",
            5_00,
            "2026-12-11",
        ),
        _item(
            "far",
            "USD",
            5_00,
            "2026-12-27",
        ),
    ]
    needed = compute_upcoming_cash_needed(items, today)
    assert needed == {"EUR": 17_47, "USD": 14_20}


def test_cadence_labels():
    assert cadence_label("month", 1) == "Monthly"
    assert cadence_label("month", 3) == "Every 3 mo"
    assert cadence_label("year", 1) == "Yearly"
    assert cadence_label("year", 2) == "Every 2 yr"


pytestmark = pytest.mark.unit
