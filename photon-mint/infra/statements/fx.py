def upsert_fx_rates(
    rows: list[tuple[(str, str, float, str)]],
) -> list[tuple[str, list]]:
    sql = """
    INSERT OR REPLACE INTO fx_rates (rate_date, quote_currency, rate_per_usd, source)
    VALUES (?, ?, ?, ?)
    """
    return [
        (
            sql,
            [
                rate_date,
                currency,
                rate,
                source,
            ],
        )
        for (
            rate_date,
            currency,
            rate,
            source,
        ) in rows
    ]


def select_fx_rates() -> tuple[str, list]:
    sql = "SELECT rate_date, quote_currency, rate_per_usd, source FROM fx_rates"
    return sql, []


def select_latest_fx_rates() -> tuple[str, list]:
    sql = """
    SELECT rate_date, quote_currency, rate_per_usd, source, fetched_at
    FROM fx_rates
    WHERE (quote_currency, rate_date) IN (
        SELECT quote_currency, MAX(rate_date) FROM fx_rates GROUP BY quote_currency
    )
    ORDER BY quote_currency
    """
    return sql, []


def select_fx_meta() -> tuple[str, list]:
    sql = """
    SELECT rate_date, source, fetched_at FROM fx_rates
    WHERE rate_date = (SELECT MAX(rate_date) FROM fx_rates)
    ORDER BY fetched_at DESC, CASE WHEN source = 'freedomkz' THEN 0 ELSE 1 END, source
    LIMIT 1
    """
    return sql, []


def select_fx_meta_for_date(rate_date: str) -> tuple[str, list]:
    sql = """
    SELECT rate_date, source, fetched_at FROM fx_rates
    WHERE rate_date = ?
    ORDER BY fetched_at DESC, CASE WHEN source = 'freedomkz' THEN 0 ELSE 1 END, source
    LIMIT 1
    """
    return sql, [rate_date]


def has_fx_rates(rate_date: str) -> tuple[str, list]:
    sql = "SELECT 1 FROM fx_rates WHERE rate_date = ? LIMIT 1"
    return sql, [rate_date]
