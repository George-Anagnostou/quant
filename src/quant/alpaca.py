"""Historical US equities only. Never send credentials to a trading endpoint."""

from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import polars as pl

from quant.calendars import EASTERN, latest_completed_session


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def credentials():
    directory = os.getenv("CREDENTIALS_DIRECTORY")

    def read(name):
        value = (
            Path(directory, name).read_text().strip()
            if directory
            else os.getenv(name, "")
        )
        if not value or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise RuntimeError(f"Missing or invalid {name}")
        return value

    return {
        "APCA-API-KEY-ID": read("APCA_API_KEY_ID"),
        "APCA-API-SECRET-KEY": read("APCA_API_SECRET_KEY"),
    }


def _bars(symbols, start, end, adjustment, headers):
    opener = build_opener(_NoRedirect())
    params = dict(
        symbols=",".join(symbols),
        timeframe="1Day",
        feed="sip",
        start=start.isoformat(),
        end=end.isoformat(timespec="seconds"),
        adjustment=adjustment,
        sort="asc",
        limit=10000,
    )
    seen = set()
    bars = {}
    for _ in range(100):
        url = "https://data.alpaca.markets/v2/stocks/bars?" + urlencode(params)
        try:
            with opener.open(Request(url, headers=headers), timeout=30) as response:
                page = json.load(response)
        except HTTPError as error:
            raise RuntimeError(
                f"Alpaca historical SIP bars: HTTP {error.code}"
            ) from None
        except OSError:
            raise RuntimeError("Alpaca market data request failed") from None
        for symbol, values in page["bars"].items():
            if symbol not in symbols:
                raise ValueError("Unexpected Alpaca symbol")
            for bar in values:
                stamp = datetime.fromisoformat(bar["t"])
                if stamp.tzinfo is None:
                    raise ValueError("Missing Alpaca timezone")
                day = stamp.astimezone(EASTERN).date()
                if (
                    not start <= day <= end.astimezone(EASTERN).date()
                    or (symbol, day) in bars
                ):
                    raise ValueError("Unexpected or duplicate Alpaca session")
                if (
                    type(bar["c"]) not in (int, float)
                    or not math.isfinite(bar["c"])
                    or bar["c"] <= 0
                ):
                    raise ValueError("Invalid Alpaca close")
                if adjustment == "split":
                    volume = bar["v"]
                    if (
                        type(volume) not in (int, float)
                        or not math.isfinite(volume)
                        or volume < 0
                        or int(volume) != volume
                    ):
                        raise ValueError("Invalid Alpaca volume")
                bars[symbol, day] = bar
        token = page.get("next_page_token")
        if not token:
            return bars
        if token in seen:
            raise RuntimeError("Repeated Alpaca page token")
        seen.add(token)
        params["page_token"] = token
        time.sleep(0.35)
    raise RuntimeError("Alpaca pagination limit reached")


def history(symbols: list[str], start: date) -> pl.DataFrame:
    from quant.market_data import MARKET_DATA_SCHEMA

    if any(not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,31}", s) for s in symbols):
        raise ValueError("Expected US equity symbols")
    # Exclude the latest 15 minutes even for a subscription with live SIP.
    now = datetime.now(timezone.utc)
    latest = latest_completed_session(now)
    end = min(
        now - timedelta(minutes=16),
        datetime.combine(latest, datetime.max.time(), EASTERN),
    )
    rows = []
    headers = credentials()
    for i in range(0, len(symbols), 50):
        batch = symbols[i : i + 50]
        split = _bars(batch, start, end, "split", headers)
        adjusted = _bars(batch, start, end, "all", headers)
        if split.keys() != adjusted.keys():
            raise RuntimeError("Alpaca split and fully adjusted sessions disagree")
        for (symbol, day), bar in split.items():
            rows.append(
                (
                    day,
                    symbol,
                    bar["o"],
                    bar["h"],
                    bar["l"],
                    bar["c"],
                    adjusted[symbol, day]["c"],
                    bar["c"],
                    bar["v"],
                )
            )
    return pl.DataFrame(rows, schema=MARKET_DATA_SCHEMA, orient="row")


def probe():
    latest = latest_completed_session()
    frame = history(["SPY"], latest - timedelta(days=10))
    if frame.is_empty() or frame["Date"].max() != latest:
        raise RuntimeError(f"Missing Alpaca SIP close for SPY on {latest}")
    print(f"Verified Alpaca SIP split and fully adjusted SPY bars through {latest}")


if __name__ == "__main__":
    probe()
