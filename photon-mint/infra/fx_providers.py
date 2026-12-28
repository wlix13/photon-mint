import json
import math
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

from domain.currency import PIVOT_CURRENCY

NBK_QUOTE_CURRENCY = "KZT"
NBK_URL = "https://nationalbank.kz/rss/get_rates.cfm?fdate={day}.{month}.{year}"
FREEDOMKZ_URL = "https://allratestoday.com/api/v1/bank-rates/kz/freedomkz"

FetchText = Callable[[str, dict[str, str]], Awaitable[tuple[int, str]]]
"""HTTP fetcher returning (status, body) so providers avoid HTTP client imports."""


class FxProviderError(Exception):
    pass


def _normalize_kzt_quotes(kzt_per_unit: dict[str, Decimal]) -> dict[str, float]:
    if PIVOT_CURRENCY not in kzt_per_unit:
        raise FxProviderError("provider response missing USD quote")
    kzt_per_usd = kzt_per_unit[PIVOT_CURRENCY]
    kzt_rate = float(kzt_per_usd)
    if not math.isfinite(kzt_rate) or kzt_rate <= 0:
        raise FxProviderError("provider response invalid USD quote")
    rates = {PIVOT_CURRENCY: 1.0, NBK_QUOTE_CURRENCY: kzt_rate}
    for code, per_unit in kzt_per_unit.items():
        if (
            code in (PIVOT_CURRENCY, NBK_QUOTE_CURRENCY)
            or not per_unit.is_finite()
            or per_unit <= 0
        ):
            continue
        derived = float(kzt_per_usd / per_unit)
        if not math.isfinite(derived) or derived <= 0:
            continue
        rates[code] = derived
    return rates


def parse_nbk_xml(body: str) -> dict[str, float]:
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as e:
        raise FxProviderError(f"nbk response is not valid XML: {e}") from None
    kzt_per_unit: dict[str, Decimal] = {}
    for item in root.iter("item"):
        code = item.findtext("title", "").strip().upper()
        raw_rate = item.findtext("description", "").strip()
        raw_quant = item.findtext("quant", "").strip() or "1"
        if not code or not raw_rate:
            continue
        try:
            rate = Decimal(raw_rate)
            quant = Decimal(raw_quant)
        except InvalidOperation:
            continue
        if not rate.is_finite() or not quant.is_finite() or rate <= 0 or quant <= 0:
            continue
        kzt_per_unit[code] = rate / quant
    return _normalize_kzt_quotes(kzt_per_unit)


def parse_freedomkz(body: str) -> dict[str, float]:
    try:
        data = json.loads(body)
    except json.JSONDecodeError as e:
        raise FxProviderError(f"freedomkz response is not valid JSON: {e}") from None
    entries: list = []
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        for key in (
            "rates",
            "data",
            "results",
            "items",
        ):
            value = data.get(key)
            if isinstance(value, list):
                entries = value
                break
    mid_kzt: dict[str, Decimal] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_code = entry.get("code", entry.get("currency", entry.get("iso", "")))
        code = str(raw_code if raw_code is not None else "").strip().upper()
        raw_buy = entry.get("buy")
        raw_sell = entry.get("sell")
        if not code or raw_buy is None or raw_sell is None:
            continue
        try:
            buy = Decimal(str(raw_buy))
            sell = Decimal(str(raw_sell))
        except InvalidOperation:
            continue
        if not buy.is_finite() or not sell.is_finite() or buy <= 0 or sell <= 0:
            continue
        mid_kzt[code] = (buy + sell) / 2
    return _normalize_kzt_quotes(mid_kzt)


class NbkXmlProvider:
    def __init__(self, fetch_text: FetchText) -> None:
        self._fetch_text = fetch_text

    async def fetch_rates(self, target_date: date) -> dict[str, float]:
        url = NBK_URL.format(
            day=f"{target_date.day:02d}",
            month=f"{target_date.month:02d}",
            year=target_date.year,
        )
        status, body = await self._fetch_text(
            url,
            {},
        )
        if status != 200:
            raise FxProviderError(f"nbk fetch returned status {status}")
        return parse_nbk_xml(body)


class AllRatesTodayProvider:
    def __init__(
        self,
        fetch_text: FetchText,
        api_key: str,
    ) -> None:
        self._fetch_text = fetch_text
        self._api_key = api_key

    async def fetch_rates(self, target_date: date) -> dict[str, float]:
        status, body = await self._fetch_text(
            FREEDOMKZ_URL, {"Authorization": f"Bearer {self._api_key}"}
        )
        if status != 200:
            raise FxProviderError(f"freedomkz fetch returned status {status}")
        return parse_freedomkz(body)
