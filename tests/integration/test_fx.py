from datetime import date
from pathlib import Path

import pytest
from domain.currency import convert_minor
from domain.models import DomainValidationError
from infra.cron import ingest_fx_rates, prefetch_missing_rates
from infra.fx_providers import (
    FxProviderError,
    NbkXmlProvider,
    parse_freedomkz,
    parse_nbk_xml,
)
from infra.fx_table import FxRateTable

FIXTURE = Path(__file__).parent / "fixtures" / "nbk_20261212.xml"


def fake_fetch(responses: dict[str, tuple[int, str]]):
    calls: list[tuple[str, dict]] = []

    async def _fetch(url: str, headers: dict):
        calls.append((url, dict(headers)))
        return responses[url]

    _fetch.calls = calls
    return _fetch


def test_parse_nbk_xml_normalizes_to_per_usd():
    rates = parse_nbk_xml(FIXTURE.read_text())
    assert rates["USD"] == 1.0
    assert rates["KZT"] == pytest.approx(469.33)
    assert rates["EUR"] == pytest.approx(469.33 / 508.38)
    assert rates["RUB"] == pytest.approx(469.33 / 5.66)


def test_parse_nbk_xml_missing_usd_raises():
    body = """
    <rates><item><title>EUR</title><description>508.38</description><quant>1</quant></item></rates>
    """
    with pytest.raises(FxProviderError):
        parse_nbk_xml(body)


def test_parse_nbk_xml_skips_malformed_items():
    body = """
    <rates>
      <item><title>USD</title><description>469.33</description><quant>1</quant></item>
      <item><title>XXX</title><description>not-a-number</description><quant>1</quant></item>
      <item><title></title><description>1</description><quant>1</quant></item>
    </rates>
    """
    rates = parse_nbk_xml(body)
    assert set(rates) == {"USD", "KZT"}


def test_parse_freedomkz_normalizes_mid_rates():
    body = """
    {"rates": [
      {"code": "USD", "buy": "465.00", "sell": "471.00"},
      {"code": "EUR", "buy": "506.00", "sell": "510.00"}
    ]}
    """
    rates = parse_freedomkz(body)
    assert rates["USD"] == 1.0
    assert rates["KZT"] == pytest.approx((465.00 + 471.00) / 2)
    mid_eur = (506.00 + 510.00) / 2
    assert rates["EUR"] == pytest.approx(((465.00 + 471.00) / 2) / mid_eur)


def test_parse_freedomkz_unexpected_shape_raises():
    with pytest.raises(FxProviderError):
        parse_freedomkz('{"error": "denied"}')


async def test_nbk_provider_builds_dated_url():
    responses = {
        "https://nationalbank.kz/rss/get_rates.cfm?fdate=12.12.2026": (
            200,
            FIXTURE.read_text(),
        )
    }
    provider = NbkXmlProvider(fake_fetch(responses))
    rates = await provider.fetch_rates(date(2026, 12, 12))
    assert rates["USD"] == 1.0
    assert rates["KZT"] == pytest.approx(469.33)


async def test_nbk_provider_non_200_raises():
    url = "https://nationalbank.kz/rss/get_rates.cfm?fdate=12.12.2026"
    fetcher = fake_fetch({url: (500, "oops")})
    with pytest.raises(FxProviderError):
        await NbkXmlProvider(fetcher).fetch_rates(date(2026, 12, 12))


async def test_ingest_fx_rates_primary_and_gap_fill():
    url = "https://nationalbank.kz/rss/get_rates.cfm?fdate=12.12.2026"
    nbk_body = FIXTURE.read_text()
    freedom_body = '{"rates": [{"code": "USD", "buy": "465", "sell": "470"}]}'
    fetcher = fake_fetch(
        {
            url: (200, nbk_body),
            "https://allratestoday.com/api/v1/bank-rates/kz/freedomkz": (
                200,
                freedom_body,
            ),
        }
    )
    saved: list = []

    class FakeRepo:
        async def upsert_fx_rates(self, rows):
            saved.extend(rows)

    count = await ingest_fx_rates(
        FakeRepo(),
        date(2026, 12, 12),
        fetcher,
        "key",
    )
    assert count >= 3
    by_code = {row[1]: row for row in saved}
    assert by_code["KZT"][3] == "freedomkz"
    assert by_code["KZT"][2] == pytest.approx((465 + 470) / 2)
    assert by_code["EUR"][3] == "nbk"
    assert by_code["USD"][3] == "freedomkz"


async def test_ingest_fx_rates_swallows_provider_failures():
    class FakeRepo:
        async def upsert_fx_rates(self, rows):
            raise AssertionError("nothing should be saved")

    async def failing_fetch(url, headers):
        return 500, "down"

    count = await ingest_fx_rates(
        FakeRepo(),
        date(2026, 12, 12),
        failing_fetch,
        None,
    )
    assert count == 0


async def test_rate_table_lookup_waterfall():
    table = FxRateTable(
        [
            {
                "rate_date": "2026-12-10",
                "quote_currency": "EUR",
                "rate_per_usd": 0.9,
            },
            {
                "rate_date": "2026-12-12",
                "quote_currency": "EUR",
                "rate_per_usd": 0.95,
            },
            {
                "rate_date": "2026-12-12",
                "quote_currency": "KZT",
                "rate_per_usd": 469.33,
            },
        ]
    )
    assert (
        await table.exact_rate(
            "EUR",
            date(2026, 12, 12),
        )
        == 0.95
    )
    prior = await table.latest_rate_at_or_before(
        "EUR",
        date(2026, 12, 11),
    )
    assert prior == (
        0.9,
        date(2026, 12, 10),
    )
    earliest = await table.earliest_rate("EUR")
    assert earliest == (
        0.9,
        date(2026, 12, 10),
    )
    assert (
        await table.exact_rate(
            "RUB",
            date(2026, 12, 12),
        )
        is None
    )


async def test_rate_table_latest_rate_with_unsorted_long_series():
    rows = [
        {
            "rate_date": f"2026-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}",
            "quote_currency": "EUR",
            "rate_per_usd": float(i),
        }
        for i in reversed(range(500))
    ]
    rows.append(
        {
            "rate_date": "2027-01-01",
            "quote_currency": "EUR",
            "rate_per_usd": 999.0,
        }
    )
    table = FxRateTable(rows)
    assert (
        await table.latest_rate_at_or_before(
            "EUR",
            date(2025, 12, 31),
        )
        is None
    )
    latest = await table.latest_rate_at_or_before(
        "EUR",
        date(2027, 6, 1),
    )
    assert latest == (
        999.0,
        date(2027, 1, 1),
    )
    mid = await table.latest_rate_at_or_before(
        "EUR",
        date(2026, 6, 15),
    )
    assert mid is not None
    assert mid[1] <= date(2026, 6, 15)
    exact = await table.exact_rate(
        "EUR",
        mid[1],
    )
    assert exact == mid[0]


async def test_convert_minor_via_rate_table():
    table = FxRateTable(
        [
            {
                "rate_date": "2026-12-12",
                "quote_currency": "KZT",
                "rate_per_usd": 470.0,
            }
        ]
    )
    result = await convert_minor(
        94_000,
        "KZT",
        "USD",
        date(2026, 12, 12),
        table,
    )
    assert result.amount_minor == 200
    assert result.rate_date == date(2026, 12, 12)
    assert not result.is_estimated
    assert not result.is_unavailable


async def test_convert_minor_unavailable_currency():
    table = FxRateTable([])
    result = await convert_minor(
        100_00,
        "EUR",
        "USD",
        date(2026, 12, 12),
        table,
    )
    assert result.amount_minor is None
    assert result.is_unavailable


class FakePrefetchRepo:
    def __init__(self, existing_dates):
        self.existing = set(existing_dates)
        self.saved: list = []

    async def has_fx_rates(self, rate_date):
        return rate_date in self.existing

    async def upsert_fx_rates(self, rows):
        self.saved.extend(rows)


async def test_prefetch_fetches_each_missing_date_once():
    repo = FakePrefetchRepo({"2026-12-10"})
    fetcher = fake_fetch(
        {
            "https://nationalbank.kz/rss/get_rates.cfm?fdate=11.12.2026": (
                200,
                FIXTURE.read_text().replace("12.12.2026", "11.12.2026"),
            ),
            "https://nationalbank.kz/rss/get_rates.cfm?fdate=12.12.2026": (
                200,
                FIXTURE.read_text(),
            ),
        }
    )
    await prefetch_missing_rates(
        repo,
        [
            date(2026, 12, 12),
            date(2026, 12, 11),
            date(2026, 12, 10),
        ],
        fetcher,
    )
    assert {row[0] for row in repo.saved} == {"2026-12-11", "2026-12-12"}
    assert len(fetcher.calls) == 2


async def test_prefetch_swallows_failures():
    repo = FakePrefetchRepo([])

    async def failing_fetch(url, headers):
        return 500, "down"

    await prefetch_missing_rates(
        repo,
        [date(2026, 12, 12)],
        failing_fetch,
    )
    assert repo.saved == []


async def test_prefetch_without_fetcher_is_noop():
    repo = FakePrefetchRepo([])
    await prefetch_missing_rates(
        repo,
        [date(2026, 12, 12)],
        None,
    )
    assert repo.saved == []


def test_parse_major_rejects_garbage():
    with pytest.raises(DomainValidationError):
        parse_major_to_minor_bad("12,3.4.5")


def parse_major_to_minor_bad(raw):
    from domain.models import parse_major_to_minor

    return parse_major_to_minor(raw, "USD")


pytestmark = pytest.mark.integration
