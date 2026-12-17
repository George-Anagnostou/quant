"""Supported crypto instruments use the USD pair as their security identity."""

CRYPTO_CALENDAR = "CRYPTO_UTC"
# Bare tickers (including BTC and ETH) belong to exchange-listed securities.
CRYPTO_ASSETS = {
    "BTC-USD": "BTC-USD",
    "ETH-USD": "ETH-USD",
    "SOL-USD": "SOL-USD",
    "PSOL-USD": None,  # Reserved until a reliable price source is available.
}


def is_crypto_symbol(symbol: str) -> bool:
    return symbol.strip().upper() in CRYPTO_ASSETS


def yahoo_symbol_for(symbol: str) -> str | None:
    return CRYPTO_ASSETS.get(symbol.strip().upper())


def priced_crypto_symbols() -> list[str]:
    return [symbol for symbol, ticker in CRYPTO_ASSETS.items() if ticker is not None]
