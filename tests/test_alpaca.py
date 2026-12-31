import io
import json
import os
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from quant.ingestion import IngestionService
from quant.market_data import get_market_history
from quant.market_store import MarketDataRepository


DAY = date(2026, 1, 5)


def page(symbol, close, token=None):
    bar = dict(t="2026-01-05T05:00:00Z", o=101, h=110, l=90, c=close, v=123)
    return io.BytesIO(
        json.dumps(dict(bars={symbol: [bar]}, next_page_token=token)).encode()
    )


@patch.dict(
    os.environ,
    {
        "APCA_API_KEY_ID": "test",
        "APCA_API_SECRET_KEY": "secret",
        "CREDENTIALS_DIRECTORY": "",
    },
)
@patch("quant.alpaca.build_opener")
class AlpacaTests(TestCase):
    @patch("quant.alpaca.time.sleep")
    def test_batch_pages_match_by_symbol_and_session(self, sleep, opener):
        request = opener.return_value.open
        request.side_effect = [
            page("BRK.B", 103, "next"),
            page("AAPL", 104),
            page("AAPL", 89, "more"),
            page("BRK.B", 80),
        ]
        frame = get_market_history(["BRK.B", "AAPL"], DAY)
        self.assertEqual(
            frame.select("Symbol", "Date", "Close", "Adjusted Close").rows(),
            [("BRK.B", DAY, 103, 80), ("AAPL", DAY, 104, 89)],
        )
        for call, adjustment in zip(
            request.call_args_list, ["split", "split", "all", "all"], strict=True
        ):
            req = call.args[0]
            url = urlsplit(req.full_url)
            self.assertEqual(url.hostname, "data.alpaca.markets")
            self.assertNotIn("secret", req.full_url)
            self.assertEqual(req.get_header("Apca-api-secret-key"), "secret")
            params = parse_qs(url.query)
            self.assertEqual(params["symbols"], ["BRK.B,AAPL"])
            self.assertEqual(params["feed"], ["sip"])
            self.assertEqual(params["adjustment"], [adjustment])
            self.assertEqual(params["timeframe"], ["1Day"])

    def test_incomplete_adjustments_rejected(self, opener):
        opener.return_value.open.side_effect = [page("AAPL", 100), page("MSFT", 101)]
        with self.assertRaisesRegex(RuntimeError, "disagree"):
            get_market_history(["AAPL", "MSFT"], DAY)

    def test_bad_volume_is_not_truncated_to_whole_shares(self, opener):
        response = json.load(page("SPY", 100))
        response["bars"]["SPY"][0]["v"] = 10.5
        opener.return_value.open.return_value = io.BytesIO(
            json.dumps(response).encode()
        )
        with self.assertRaisesRegex(ValueError, "volume"):
            get_market_history(["SPY"], DAY)

    def test_duplicate_page_does_not_duplicate_observations(self, opener):
        opener.return_value.open.side_effect = [
            page("SPY", 100, "next"),
            page("SPY", 100),
        ]
        with (
            patch("quant.alpaca.time.sleep"),
            self.assertRaisesRegex(ValueError, "duplicate"),
        ):
            get_market_history(["SPY"], DAY)

    def test_failure_never_switches_to_yahoo(self, opener):
        opener.return_value.open.side_effect = OSError("offline")
        with (
            patch("quant.market_data.urlopen", side_effect=AssertionError("Yahoo")),
            self.assertRaisesRegex(RuntimeError, "Alpaca"),
        ):
            get_market_history(["AAPL"], DAY)

    def test_cutover_preserves_old_rows_without_using_them(self, opener):
        opener.return_value.open.side_effect = [
            page("SPY", 100),
            page("SPY", 99),
            page("SPY", 105),
            page("SPY", 103),
        ]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "market.db"
            repo = MarketDataRepository(path)
            repo.save(get_market_history(["SPY"], DAY), provider="yahoo")
            self.assertTrue(repo.load(["SPY"]).is_empty())
            self.assertTrue(repo.coverage(["SPY"]).is_empty())
            self.assertTrue(repo.readiness_inputs(["SPY"], DAY, DAY)[1].is_empty())
            result = IngestionService(path).synchronize(
                symbols=["SPY"], today=DAY, horizon=DAY
            )
            self.assertEqual(result["status"], "complete")
            self.assertEqual(repo.load(["SPY"])["Close"].item(), 105)
            self.assertEqual(repo.load(["SPY"], provider="yahoo")["Close"].item(), 100)
            self.assertEqual(repo.coverage(["SPY"])["Session Count"].item(), 1)
