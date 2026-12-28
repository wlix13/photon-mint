from bisect import bisect_right
from datetime import date


class FxRateTable:
    """In-memory RateLookup over fx_rates, loaded once per request."""

    def __init__(self, rows: list[dict]) -> None:
        self._exact: dict[tuple[str, str], float] = {}
        self._dates: dict[str, list[str]] = {}
        self._rates: dict[str, list[float]] = {}
        for row in rows:
            rate = float(row["rate_per_usd"])
            currency = row["quote_currency"]
            self._exact[(row["rate_date"], currency)] = rate
            self._dates.setdefault(currency, []).append(row["rate_date"])
            self._rates.setdefault(currency, []).append(rate)
        for currency, dates in self._dates.items():
            order = sorted(range(len(dates)), key=dates.__getitem__)
            self._dates[currency] = [dates[i] for i in order]
            self._rates[currency] = [self._rates[currency][i] for i in order]

    async def exact_rate(
        self,
        currency: str,
        on_date: date,
    ) -> float | None:
        return self._exact.get((on_date.isoformat(), currency))

    async def latest_rate_at_or_before(
        self,
        currency: str,
        on_date: date,
    ) -> tuple[float, date] | None:
        dates = self._dates.get(currency)
        if not dates:
            return None
        idx = bisect_right(dates, on_date.isoformat()) - 1
        if idx < 0:
            return None
        return self._rates[currency][idx], date.fromisoformat(dates[idx])

    async def earliest_rate(self, currency: str) -> tuple[float, date] | None:
        dates = self._dates.get(currency)
        if not dates:
            return None
        return self._rates[currency][0], date.fromisoformat(dates[0])
