import unittest
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import polars as pl

from quant.calendars import latest_completed_session
from quant.market_data import get_sp500_market_history


class LatestMarketDataTests(unittest.TestCase):
    @patch("quant.market_data.get_market_history")
    def test_sp500_history_omits_constituents_without_bars(
        self,
        get_market_history,
    ) -> None:
        constituents = pl.DataFrame(
            {
                "Symbol": ["AAPL", "MISSING"],
                "Company": ["Apple Inc.", "Missing Inc."],
            }
        )
        get_market_history.return_value = pl.DataFrame(
            {
                "Date": [date(2026, 8, 21)],
                "Symbol": ["AAPL"],
                "Open": [223.0],
                "High": [226.0],
                "Low": [222.0],
                "Close": [225.50],
                "Adjusted Close": [225.50],
                "Last Price": [225.50],
                "Volume": [2_000_000],
            }
        )

        result = get_sp500_market_history(constituents)

        self.assertEqual(result.get_column("Symbol").to_list(), ["AAPL"])

    def test_accepts_current_session_only_after_settlement_cutoff(self) -> None:
        eastern = ZoneInfo("America/New_York")
        session = date(2026, 8, 25)

        self.assertEqual(
            latest_completed_session(datetime(2026, 8, 25, 19, 59, tzinfo=eastern)),
            date(2026, 8, 24),
        )
        self.assertEqual(
            latest_completed_session(datetime(2026, 8, 25, 20, 0, tzinfo=eastern)),
            session,
        )


if __name__ == "__main__":
    unittest.main()
