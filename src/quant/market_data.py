from collections.abc import Iterable
from datetime import date, datetime, time, timedelta, timezone
import json
import logging
from urllib.parse import quote
from urllib.request import Request, urlopen

from lxml import html as lxml_html
import polars as pl

from quant import alpaca
from quant.calendars import latest_completed_session
from quant.crypto_assets import CRYPTO_CALENDAR, is_crypto_symbol, yahoo_symbol_for


S_AND_P_500_CONSTITUENTS_URL = (
    "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
)
MARKET_DATA_SCHEMA = {
    "Date": pl.Date,
    "Symbol": pl.String,
    "Open": pl.Float64,
    "High": pl.Float64,
    "Low": pl.Float64,
    "Close": pl.Float64,
    "Adjusted Close": pl.Float64,
    "Last Price": pl.Float64,
    "Volume": pl.Int64,
}


def normalize_symbol(symbol: str) -> str:
    """Use the provider share-class spelling at explicit symbol intake boundaries."""
    return symbol.strip().upper()


def _crypto_rows(symbol, start, last):
    ticker = yahoo_symbol_for(symbol)
    if not ticker:
        raise ValueError("No crypto price source")
    zone = timezone.utc
    first = int(datetime.combine(start, time(), zone).timestamp())
    rows = []
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker, safe='')}"
        f"?period1={first}&period2={last}&interval=1d"
    )
    with urlopen(
        Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=8
    ) as response:
        chart = json.load(response)["chart"]["result"][0]
    meta = chart["meta"]
    if (
        meta["symbol"] != ticker
        or meta["currency"] != "USD"
        or meta["exchangeTimezoneName"] != "UTC"
        or meta["instrumentType"] != "CRYPTOCURRENCY"
    ):
        raise ValueError("Unexpected Yahoo instrument")
    prices = chart["indicators"]["quote"][0]
    adjusted = chart["indicators"]["adjclose"][0]["adjclose"]
    for i, stamp in enumerate(chart["timestamp"]):
        day = datetime.fromtimestamp(stamp, zone).date()
        close = prices["close"][i]
        if day >= start and close and adjusted[i]:
            rows.append(
                (
                    day,
                    symbol,
                    prices["open"][i],
                    prices["high"][i],
                    prices["low"][i],
                    close,
                    adjusted[i],
                    close,
                    prices["volume"][i],
                )
            )
    return rows


def get_sp500_constituents() -> pl.DataFrame:
    request = Request(
        S_AND_P_500_CONSTITUENTS_URL,
        headers={"User-Agent": "quant/0.1 (portfolio research)"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            html = response.read()
        document = lxml_html.fromstring(html)
        table = document.get_element_by_id("constituents")
    except Exception as error:
        raise RuntimeError("Unable to load S&P 500 constituents") from error
    rows = []
    for row in table.xpath(".//tbody/tr"):
        cells = row.xpath("./td")
        if len(cells) < 2:
            continue
        rows.append(
            {
                "Symbol": "".join(cells[0].itertext()).strip(),
                "Company": "".join(cells[1].itertext()).strip(),
            }
        )

    return pl.DataFrame(
        rows,
        schema={"Symbol": pl.String, "Company": pl.String},
    )


def get_market_history(
    symbols: Iterable[str],
    start: date | None = None,
) -> pl.DataFrame:
    symbols = list(
        dict.fromkeys(symbol.strip().upper() for symbol in symbols if symbol.strip())
    )
    if not symbols:
        return pl.DataFrame(schema=MARKET_DATA_SCHEMA)

    equities = [s for s in symbols if not is_crypto_symbol(s)]
    crypto = [s for s in symbols if is_crypto_symbol(s) and yahoo_symbol_for(s)]
    start = start or latest_completed_session() - timedelta(days=10)
    frames = []
    if equities:
        frames.append(alpaca.history(equities, start))
    if crypto:
        last = int(datetime.now().timestamp())
        cutoff = latest_completed_session(calendar=CRYPTO_CALENDAR)
        rows = []
        for symbol in crypto:
            try:
                rows.extend(_crypto_rows(symbol, start, last))
            except Exception as error:
                logging.getLogger(__name__).warning(
                    "Crypto chart unavailable for %s: %s", symbol, type(error).__name__
                )
        frames.append(
            pl.DataFrame(rows, schema=MARKET_DATA_SCHEMA, orient="row").filter(
                pl.col("Date") <= cutoff
            )
        )
    if not frames:
        raise RuntimeError("No price source for requested symbols")
    return pl.concat(frames)


def get_latest_market_data(symbols: Iterable[str]) -> pl.DataFrame:
    symbols = list(
        dict.fromkeys(symbol.strip().upper() for symbol in symbols if symbol.strip())
    )
    if not symbols:
        return pl.DataFrame(
            schema={
                "Symbol": pl.String,
                "Last Price": pl.Float64,
                "Volume": pl.Int64,
            }
        )

    history = get_market_history(symbols)
    latest = (
        history.sort("Date").group_by("Symbol", maintain_order=True).last().drop("Date")
    )
    return pl.DataFrame({"Symbol": symbols}).join(latest, on="Symbol", how="left")


def latest_market_snapshot(history: pl.DataFrame) -> pl.DataFrame:
    return (
        history.sort(["Symbol", "Date"])
        .group_by("Symbol", maintain_order=True)
        .last()
        .select(history.columns)
    )


def get_sp500_market_data() -> pl.DataFrame:
    return latest_market_snapshot(get_sp500_market_history())


def get_sp500_market_history(
    constituents: pl.DataFrame | None = None,
) -> pl.DataFrame:
    constituents = (
        constituents if constituents is not None else get_sp500_constituents()
    )
    history = get_market_history(constituents.get_column("Symbol").to_list())
    return constituents.join(
        history,
        on="Symbol",
        how="inner",
        validate="1:m",
    ).select(
        "Date",
        "Symbol",
        "Company",
        "Open",
        "High",
        "Low",
        "Close",
        "Adjusted Close",
        "Last Price",
        "Volume",
    )
