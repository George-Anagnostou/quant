"""Portfolio review markdown report — synthetic lots and stored bars only."""

from __future__ import annotations

import json
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import polars as pl

from quant.calendars import sessions
from quant.cli import main
from quant.database import database_connection
from quant.market_store import MarketDataRepository
from quant.portfolio_contracts import PortfolioWrite
from quant.review import build_review_report, write_review_report
from quant.user_data import UserDataRepository


def _seed_bars(path: Path, symbols: list[str], end: date, sessions_needed: int = 30) -> list[date]:
    days = sessions(end - timedelta(days=sessions_needed * 2 + 10), end)
    days = days[-sessions_needed:]
    rows = []
    for index, day in enumerate(days):
        for offset, symbol in enumerate(symbols):
            price = 100.0 + index + offset * 10
            rows.append(
                {
                    "Date": day,
                    "Symbol": symbol,
                    "Close": price,
                    "Adjusted Close": price,
                    "High": price + 1,
                    "Low": price - 1,
                    "Volume": 1000 + index,
                }
            )
    MarketDataRepository(path).save(pl.DataFrame(rows))
    with database_connection(path) as db:
        db.execute("UPDATE securities SET currency='USD',calendar='XNYS'")
    return days


class ReviewReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "quant.db"
        self.repo = UserDataRepository(self.path)
        self.as_of = date(2026, 11, 4)  # Wednesday
        # Long-term lot (>365 days before as_of) and short-term lot.
        opening = PortfolioWrite(
            importKey="review-opening",
            expectedRevision=0,
            effectiveDate="2026-10-01",
            source="synthetic-review-fixture",
            reason="Seed review portfolio",
            actions=[
                {
                    "action": "account",
                    "account": {
                        "name": "JPMorgan brokerage",
                        "currency": "USD",
                        "accountType": "Brokerage",
                        "institution": "JPMorgan",
                    },
                },
                {"action": "cash", "account": "JPMorgan brokerage", "amount": "1000"},
                {
                    "action": "add",
                    "lot": {
                        "symbol": "AAPL",
                        "account": "JPMorgan brokerage",
                        "quantity": "10",
                        "totalCost": "1000",
                        "acquired": "2024-06-01",
                        "assetClass": "Equity",
                        "strategy": "Core",
                        "sourceLotId": "long-aapl",
                    },
                },
                {
                    "action": "add",
                    "lot": {
                        "symbol": "AAPL",
                        "account": "JPMorgan brokerage",
                        "quantity": "5",
                        "totalCost": "900",
                        "acquired": "2026-08-01",
                        "assetClass": "Equity",
                        "strategy": "Core",
                        "sourceLotId": "short-aapl",
                    },
                },
                {
                    "action": "add",
                    "lot": {
                        "symbol": "MSFT",
                        "account": "JPMorgan brokerage",
                        "quantity": "2",
                        "totalCost": "700",
                        "acquired": "2025-01-15",
                        "assetClass": "Equity",
                        "strategy": "Core",
                        "sourceLotId": "msft-1",
                    },
                },
            ],
        )
        self.repo.apply_portfolio(opening)
        self.days = _seed_bars(self.path, ["AAPL", "MSFT", "SPY"], self.as_of, sessions_needed=30)

    def test_report_contains_required_sections_and_terms(self) -> None:
        report, meta = build_review_report(database=self.path, as_of=self.as_of)
        for heading in (
            "# Portfolio review",
            "## Combined view",
            "## Allocation and concentration",
            "## Short- vs long-term unrealized gains",
            "## Risk vs SPY",
            "## Diff vs prior revision",
            "## Warnings",
        ):
            self.assertIn(heading, report)
        self.assertIn("JPMorgan brokerage", report)
        self.assertIn("Short-term lots:", report)
        self.assertIn("Long-term lots:", report)
        self.assertIn("Largest position:", report)
        self.assertGreaterEqual(meta["lotCount"], 3)
        self.assertEqual(meta["date"], self.as_of.isoformat())
        # Long-term AAPL (acquired 2024-06-01) and short-term AAPL (2026-08-01).
        self.assertRegex(report, r"Short-term lots: [1-9]")
        self.assertRegex(report, r"Long-term lots: [1-9]")

    def test_risk_succeeds_with_stored_history(self) -> None:
        report, meta = build_review_report(database=self.path, as_of=self.as_of)
        self.assertNotIn("Risk vs SPY unavailable", "\n".join(meta["warnings"]))
        self.assertIn("Beta vs SPY:", report)
        self.assertIn("Cumulative return (current-share):", report)

    def test_report_never_uses_prices_after_requested_date(self):
        day = self.days[-5]
        report, _ = build_review_report(database=self.path, as_of=day)
        self.assertIn(f"through {day}", report)
        with database_connection(self.path) as db:
            db.execute("DELETE FROM daily_bars WHERE session_date > ?", (day.isoformat(),))
        self.assertEqual(build_review_report(database=self.path, as_of=day)[0], report)

    def test_partial_valuation_withholds_largest_and_accepts_late_non_null_prices(self):
        path = self.path.with_name("partial.db")
        lots = [{"action": "add", "lot": {"account": "Main", "symbol": "ABC",
                 "quantity": "1", "totalCost": "10"}} for _ in range(101)]
        lots.append({"action": "add", "lot": {"account": "Main", "symbol": "MSFT",
                     "quantity": "1", "totalCost": "100", "acquired": "2024-01-01"}})
        UserDataRepository(path).apply_portfolio(PortfolioWrite(
            importKey="partial", expectedRevision=0, effectiveDate=self.as_of, source="test", reason="open",
            actions=[{"action": "account", "account": {"name": "Main"}},
                     {"action": "cash", "account": "Main", "amount": "30"}, *lots]))
        _seed_bars(path, ["MSFT"], self.as_of)
        report, meta = build_review_report(database=path, as_of=self.as_of)
        self.assertNotIn("Largest position:", report)
        self.assertIn("Unpriced lots: 101", report)
        self.assertIn("| MSFT | 1 | $129.00", report)
        self.assertIsNone(meta["accountValue"])

    def test_refuses_database_and_aliases_as_output(self):
        alias = self.path.with_name("symlink.md")
        alias.symlink_to(self.path)
        hardlink = self.path.with_name("hardlink.md")
        hardlink.hardlink_to(self.path)
        before = self.path.read_bytes()
        for destination in (self.path, alias, hardlink, Path(str(self.path) + "-wal")):
            with self.subTest(destination=destination), self.assertRaisesRegex(ValueError, "database"):
                write_review_report(database=self.path, as_of=self.as_of, output=destination)
        self.assertEqual(self.path.read_bytes(), before)

    def test_diff_reads_only_the_analyzed_revision_beyond_first_history_page(self):
        with database_connection(self.path) as db:
            db.executemany("INSERT INTO portfolio_changes VALUES ('local-admin',?,?,?)",
                           [(f"prior-{n}", n, json.dumps({"padding":"x" * 8500})) for n in range(2, 1001)])
            db.execute("UPDATE portfolio_state SET revision=1000")
        self.repo.apply_portfolio(PortfolioWrite(
            importKey="recent", expectedRevision=1000, effectiveDate=self.as_of, source="test",
            reason="Deposit", actions=[{"action":"deposit", "account":"JPMorgan brokerage","amount":"1"}]))
        report, _ = build_review_report(database=self.path, as_of=self.as_of)
        self.assertIn("Revision 1000 → 1001", report)
        self.assertIn("Latest change importKey: `recent`", report)

    def test_risk_degrades_when_history_missing(self) -> None:
        empty = Path(self.tmp.name) / "empty.db"
        UserDataRepository(empty).apply_portfolio(
            PortfolioWrite(
                importKey="cash-only",
                expectedRevision=0,
                effectiveDate="2026-10-01",
                source="fixture",
                reason="Cash only",
                actions=[
                    {"action": "account", "account": {"name": "Cash acct"}},
                    {"action": "cash", "account": "Cash acct", "amount": "50"},
                ],
            )
        )
        report, meta = build_review_report(database=empty, as_of=self.as_of)
        self.assertIn("Risk vs SPY", report)
        self.assertTrue(
            any("Risk vs SPY skipped" in item or "unavailable" in item for item in meta["warnings"])
            or "No security positions" in report
        )

    def test_diff_vs_prior_revision_after_second_batch(self) -> None:
        self.repo.apply_portfolio(
            PortfolioWrite(
                importKey="deposit-1",
                expectedRevision=1,
                effectiveDate="2026-10-02",
                source="fixture",
                reason="Deposit",
                actions=[{"action": "deposit", "account": "JPMorgan brokerage", "amount": "25"}],
            )
        )
        report, meta = build_review_report(database=self.path, as_of=self.as_of)
        self.assertIn("Revision 1 → 2", report)
        self.assertIn("deposit-1", report)
        self.assertIn("$1,000.00", report)
        self.assertIn("$1,025.00", report)

    def test_write_default_path_and_cli(self) -> None:
        out_dir = Path(self.tmp.name) / "reports"
        destination = out_dir / f"review-{self.as_of}.md"
        with patch("quant.review.DEFAULT_REPORTS_DIR", out_dir):
            result = write_review_report(database=self.path, as_of=self.as_of)
        self.assertTrue(destination.exists())
        self.assertEqual(result["output"], str(destination))
        text = destination.read_text()
        self.assertIn("Combined view", text)

        buffer = StringIO()
        default_out = Path(self.tmp.name) / "cli-out.md"
        with redirect_stdout(buffer):
            main(["review", "--date", self.as_of.isoformat(), "--database", str(self.path),
                  "--output", str(default_out), "--pretty"])
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["date"], self.as_of.isoformat())
        self.assertTrue(default_out.exists())


if __name__ == "__main__":
    unittest.main()
