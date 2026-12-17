"""Phase 1B groundwork: FIFO sells, CRYPTO_UTC calendar, crypto asset IDs + bars."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

import polars as pl

from quant.calendars import (
    CALENDAR_VERSION,
    freshness,
    latest_completed_session,
    sessions,
)
from quant.crypto_assets import (
    CRYPTO_ASSETS,
    is_crypto_symbol,
    priced_crypto_symbols,
)
from quant.database import database_connection, initialize_database
from quant.ingestion import IngestionService, IngestionWorker
from quant.market_data import get_market_history, normalize_symbol
from quant.market_store import MarketDataRepository
from quant.platform_service import PlatformService
from quant.portfolio_contracts import PortfolioWrite, SaleSimulation, SellAction
from quant.portfolio_service import PortfolioService
from quant.review import build_review_report
from quant.user_data import UserDataRepository
from tests.test_market_data import FakeColumns, FakeHistory
from tests.test_research_engine import FakeProvider, bars


UTC = ZoneInfo("UTC")


class CryptoCalendarTests(unittest.TestCase):
    def test_crypto_utc_includes_weekends_and_holidays(self) -> None:
        days = sessions(date(2026, 7, 3), date(2026, 7, 5), "CRYPTO_UTC")
        self.assertEqual(days, [date(2026, 7, 3), date(2026, 7, 4), date(2026, 7, 5)])
        xnys = sessions(date(2026, 7, 3), date(2026, 7, 5), "XNYS")
        self.assertNotIn(date(2026, 7, 4), xnys)  # US Independence Day observed

    def test_latest_completed_crypto_day_is_yesterday_utc(self) -> None:
        now = datetime(2026, 11, 5, 15, 30, tzinfo=UTC)
        self.assertEqual(latest_completed_session(now, "CRYPTO_UTC"), date(2026, 11, 4))

    def test_freshness_for_crypto_calendar(self) -> None:
        now = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
        current = freshness("2026-11-04", "CRYPTO_UTC", now=now)
        self.assertEqual(current["status"], "current")
        stale = freshness("2026-11-02", "CRYPTO_UTC", now=now)
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["missingSessions"], 2)

    def test_unsupported_calendar_still_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unsupported calendar"):
            sessions(date(2026, 1, 1), date(2026, 1, 2), "LSE")


class CryptoAssetIdTests(unittest.TestCase):
    def test_stable_ids_and_yahoo_pairs(self) -> None:
        self.assertEqual(set(CRYPTO_ASSETS), {"BTC-USD", "ETH-USD", "SOL-USD", "PSOL-USD"})
        self.assertEqual(priced_crypto_symbols(), ["BTC-USD", "ETH-USD", "SOL-USD"])
        self.assertEqual(normalize_symbol("eth-usd"), "ETH-USD")
        for symbol in ("BTC", "ETH", "SOL", "PSOL", "AAPL"):
            self.assertFalse(is_crypto_symbol(symbol))
        self.assertTrue(is_crypto_symbol("SOL-USD"))
        self.assertIn("crypto-utc", CALENDAR_VERSION)

    @patch("quant.market_data.yf.download")
    def test_yahoo_keeps_etf_and_coin_separate_and_skips_reserved_pair(self, download):
        history = FakeHistory()
        for field in history.columns:
            history.columns[field] = FakeColumns({"BTC": 30, "BTC-USD": 60000}, date(2026, 1, 5))
        download.return_value = history
        frame = get_market_history(["BTC", "BTC-USD", "PSOL-USD"])
        self.assertEqual(download.call_args.kwargs["tickers"], ["BTC", "BTC-USD"])
        self.assertEqual(frame.select("Symbol", "Close").rows(), [("BTC", 30), ("BTC-USD", 60000)])

    @patch("quant.market_data.yf.download")
    def test_utc_midnight_does_not_wait_for_winter_equity_settlement(self, download):
        history = FakeHistory()
        for field in history.columns:
            history.columns[field] = FakeColumns({"ETH": 30, "ETH-USD": 3000}, date(2026, 1, 5))
        download.return_value = history
        now = datetime(2026, 1, 6, 0, 1, tzinfo=UTC)
        with patch("quant.market_data.datetime") as eastern_clock, patch("quant.calendars.datetime") as utc_clock:
            eastern_clock.now.return_value = now.astimezone(ZoneInfo("America/New_York"))
            utc_clock.now.return_value = now
            frame = get_market_history(["ETH", "ETH-USD"])
        self.assertEqual(frame["Symbol"].to_list(), ["ETH-USD"])


class FifoSellTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "quant.db"
        self.repo = UserDataRepository(self.path)
        opening = PortfolioWrite(
            importKey="fifo-open",
            expectedRevision=0,
            effectiveDate="2026-09-01",
            source="fixture",
            reason="Seed FIFO lots",
            actions=[
                {"action": "account", "account": {"name": "Brokerage"}},
                {"action": "cash", "account": "Brokerage", "amount": "0"},
                {
                    "action": "add",
                    "lot": {
                        "symbol": "ETH-USD",
                        "account": "Brokerage",
                        "quantity": "2",
                        "totalCost": "2000",
                        "acquired": "2024-01-01",
                        "sourceLotId": "old",
                    },
                },
                {
                    "action": "add",
                    "lot": {
                        "symbol": "ETH-USD",
                        "account": "Brokerage",
                        "quantity": "3",
                        "totalCost": "4500",
                        "acquired": "2025-06-01",
                        "sourceLotId": "new",
                    },
                },
            ],
        )
        self.repo.apply_portfolio(opening)

    def test_fifo_consumes_oldest_lots_with_partial_split(self) -> None:
        body = PortfolioWrite(
            importKey="fifo-sell",
            expectedRevision=1,
            effectiveDate="2026-09-02",
            source="fixture",
            reason="FIFO sell",
            actions=[
                {
                    "action": "sell",
                    "account": "Brokerage",
                    "symbol": "ETH-USD",
                    "quantity": "3",
                    "unitPrice": "1200",
                    "fees": "3",
                }
            ],
        )
        result = self.repo.apply_portfolio(body)
        sells = [change for change in result["changes"] if change["action"] == "sell"]
        self.assertEqual(len(sells), 2)
        self.assertTrue(all(change.get("fifo") for change in sells))
        # Oldest lot fully closed (qty 2), newer lot partially sold (qty 1 of 3).
        self.assertEqual(sells[0]["after"], None)
        self.assertEqual(Decimal(sells[0]["quantity"]), Decimal("2"))
        self.assertEqual(Decimal(sells[0]["removedCost"]), Decimal("2000"))
        self.assertEqual(Decimal(sells[1]["quantity"]), Decimal("1"))
        self.assertEqual(Decimal(sells[1]["removedCost"]), Decimal("1500"))
        remaining = result["after"]["lots"]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["symbol"], "ETH-USD")
        self.assertEqual(Decimal(remaining[0]["quantity"]), Decimal("2"))
        self.assertEqual(Decimal(remaining[0]["totalCost"]), Decimal("3000"))
        # Proceeds: 3*1200 - 3 fees = 3597; realized = 3597 - 3500 = 97.
        total_proceeds = sum(Decimal(change["proceeds"]) for change in sells)
        total_removed = sum(Decimal(change["removedCost"]) for change in sells)
        total_gain = sum(Decimal(change["realizedGain"]) for change in sells)
        self.assertEqual(total_proceeds, Decimal("3597"))
        self.assertEqual(total_removed, Decimal("3500"))
        self.assertEqual(total_gain, Decimal("97"))
        self.assertEqual(Decimal(result["after"]["accounts"][0]["cash"]), Decimal("3597"))
        transactions = self.repo.transactions("Brokerage")
        self.assertEqual([Decimal(t["quantity"]) for t in transactions], [2, 1])
        self.assertEqual([Decimal(t["fees"]) for t in transactions], [2, 1])
        self.assertEqual(sum(Decimal(t["realizedGain"]) for t in transactions), 97)

    def test_simulation_resolves_same_lots_as_preview_not_untagged_equity(self):
        self.repo.apply_portfolio(PortfolioWrite(
            importKey="etf", expectedRevision=1, effectiveDate="2026-09-02", source="fixture",
            reason="An untagged holding", actions=[{"action": "add", "lot": {
                "account": "Brokerage", "symbol": "ETH", "quantity": "5", "totalCost": "100"}}]))
        before = self.repo.portfolio_state()
        sale = {"action": "sell", "account": "Brokerage", "symbol": "eth-usd",
                "quantity": "3", "unitPrice": "1200", "fees": "3"}
        service = PortfolioService(self.path, "local-admin")
        simulation = service.simulate_sales(SaleSimulation(
            account="Brokerage", date="2026-09-02", sales=[sale]))
        preview = self.repo.preview_portfolio(PortfolioWrite(
            importKey="preview", expectedRevision=2, effectiveDate="2026-09-02",
            source="fixture", reason="FIFO", actions=[sale]))
        self.assertEqual([row["lotId"] for row in simulation["sales"]],
                         [change["lotId"] for change in preview["changes"]])
        self.assertEqual([row["symbol"] for row in simulation["sales"]], ["ETH-USD"] * 2)
        self.assertEqual(simulation["realizedGain"], 97)
        self.assertEqual(simulation["proceeds"], 3597)
        for invalid in ({"symbol": "AAPL"}, {"account": "Other"}, {"quantity": "6"}):
            with self.assertRaises(ValueError):
                service.simulate_sales(SaleSimulation(
                    account="Brokerage", date="2026-09-02", sales=[{**sale, **invalid}]))
        self.assertEqual(self.repo.portfolio_state(), before)

    def test_fee_rounding_respects_dust_lot_and_conserves_cash(self):
        lots = [{"action": "add", "lot": {"account": "Brokerage", "symbol": "SOL-USD",
                 "quantity": qty, "totalCost": "0", "acquired": f"2025-01-0{i}"}}
                for i, qty in enumerate(("1", "1", "1", "0.000000000001"), start=1)]
        for fee in ("0.01", "0.02"):
            sale = {"action": "sell", "account": "Brokerage", "symbol": "SOL-USD",
                    "quantity": "3.000000000001", "unitPrice": "0.5", "fees": fee}
            result = self.repo.preview_portfolio(PortfolioWrite(
                importKey="dust", expectedRevision=1, effectiveDate="2026-09-02",
                source="fixture", reason="Dust sale", actions=[*lots, sale]))
            slices = result["changes"][4:]
            self.assertTrue(all(Decimal(row["fees"]) >= 0 and Decimal(row["proceeds"]) >= 0 for row in slices))
            self.assertEqual(sum(Decimal(row["fees"]) for row in slices), Decimal(fee))
            self.assertEqual(Decimal(result["after"]["accounts"][0]["cash"]),
                             Decimal("1.5000000000005") - Decimal(fee))

    def test_explicit_lot_sell_unchanged(self) -> None:
        lots = self.repo.portfolio_state()["lots"]
        newer = next(lot for lot in lots if lot.get("sourceLotId") == "new")
        body = PortfolioWrite(
            importKey="explicit-sell",
            expectedRevision=1,
            effectiveDate="2026-09-02",
            source="fixture",
            reason="Explicit lot sell",
            actions=[
                {
                    "action": "sell",
                    "lotId": newer["id"],
                    "quantity": "1",
                    "unitPrice": "1500",
                    "fees": "0",
                }
            ],
        )
        result = self.repo.apply_portfolio(body)
        sells = [change for change in result["changes"] if change["action"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertNotIn("fifo", sells[0])
        self.assertEqual(sells[0]["lotId"], newer["id"])

    def test_sell_action_contract_accepts_fifo_shape(self) -> None:
        SellAction(
            action="sell",
            account="Brokerage",
            symbol="eth-usd",
            quantity="1",
            unitPrice="10",
        )
        with self.assertRaises(ValueError):
            SellAction(action="sell", quantity="1", unitPrice="10")


class CryptoIngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "quant.db"
        initialize_database(self.path)

    def test_explicit_mixed_sync_caps_each_instrument_at_its_own_close(self):
        friday = date(2026, 7, 10)
        sunday = date(2026, 7, 12)
        days = [friday + timedelta(days=i) for i in range(4)]
        provider = FakeProvider(bars(days, ["BTC", "BTC-USD"]))
        service = IngestionService(self.path, provider)
        run = service.synchronize(symbols=["BTC", "btc-usd"], horizon=friday,
                                  today=friday, crypto_today=sunday)
        self.assertEqual(run["status"], "complete")
        self.assertEqual(service.market.load(["BTC"])["Date"].to_list(), [friday])
        self.assertEqual(service.market.load(["BTC-USD"])["Date"].to_list(), days[:3])
        with database_connection(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM crypto_daily_bars").fetchone()[0], 3)
            db.execute("UPDATE ingestion_runs SET status='running' WHERE id=?", (run["id"],))
            db.execute("UPDATE ingestion_jobs SET status='running' WHERE run_id=?", (run["id"],))
            db.execute("DELETE FROM crypto_daily_bars WHERE session_date=?", (sunday.isoformat(),))
        service.recover(today=friday, crypto_today=sunday)
        self.assertEqual(service.market.load(["BTC-USD"])["Date"].to_list(), days[:3])
        self.assertEqual(service.market.load(["BTC"])["Date"].to_list(), [friday])

    def test_weekend_request_accepts_crypto_horizon_but_not_equities(self):
        platform = PlatformService(self.path)
        now = datetime(2026, 7, 13, 12, tzinfo=UTC)
        with patch("quant.calendars.datetime") as clock:
            clock.now.return_value = now
            platform.request_sync("coin", ["ETH-USD"], date(2026, 7, 12))
            with self.assertRaisesRegex(ValueError, "Horizon"):
                platform.request_sync("mixed", ["ETH-USD", "ETH"], date(2026, 7, 12))
            with self.assertRaisesRegex(ValueError, "No Yahoo"):
                platform.request_sync("reserved", ["PSOL-USD"], None)

    def test_utc_schedule_runs_over_weekend_and_survives_restart(self):
        friday = date(2026, 7, 10)
        days = [friday + timedelta(days=i) for i in range(3)]
        provider = FakeProvider(bars(days, priced_crypto_symbols()))
        worker = IngestionWorker(self.path, horizon=friday)
        with patch("quant.ingestion.YahooProvider", return_value=provider):
            worker._sync_crypto(days[1])
            IngestionWorker(self.path, horizon=friday)._sync_crypto(days[1])
            worker._sync_crypto(days[2])
        self.assertEqual(len(provider.calls), 2)
        self.assertFalse(worker._scheduled_run_exists(friday))
        status = PlatformService(self.path).quality()["workers"][0]
        self.assertEqual(status["name"], "crypto_daily")
        self.assertEqual(status["status"], "ok")
        self.assertEqual(status["detail"]["expectedSession"], days[2].isoformat())
        self.assertEqual(MarketDataRepository(self.path).load().height, 9)

    def test_worker_advances_crypto_clock_while_equity_clock_is_unchanged(self):
        friday = date(2026, 7, 10)
        weekend = [friday, friday + timedelta(days=1), friday + timedelta(days=2)]
        provider = FakeProvider(bars(weekend, [*priced_crypto_symbols(), "SPY", "AAPL"]))
        worker = IngestionWorker(self.path, horizon=friday)
        with (patch("quant.ingestion.YahooProvider", return_value=provider),
              patch("quant.calendars.datetime") as clock,
              patch.object(worker.stop_event, "is_set", side_effect=[False, False, False, True]),
              patch.object(worker.stop_event, "wait") as wait):
            clock.now.return_value = datetime(2026, 7, 12, 23, 59, tzinfo=UTC)
            def advance(_seconds):
                clock.now.return_value += timedelta(minutes=1)
            wait.side_effect = advance
            worker._loop()
        self.assertEqual([symbols for symbols, _ in provider.calls],
                         [priced_crypto_symbols(), ["AAPL", "SPY"], priced_crypto_symbols()])
        workers = {w["name"]: w["detail"] for w in PlatformService(self.path).quality()["workers"]}
        self.assertEqual(workers["crypto_daily"]["expectedSession"], "2026-07-12")
        self.assertEqual(workers["equity_daily"]["expectedSession"], "2026-07-10")

    def test_v4_migration_preserves_etf_and_pair_prices_and_backup(self):
        import sqlite3
        from contextlib import closing
        market = MarketDataRepository(self.path)
        day = date(2026, 7, 10)
        market.save(pl.DataFrame({"Date": [day, day], "Symbol": ["BTC", "BTC-USD"],
                                  "Close": [30., 60000.], "Adjusted Close": [30., 60000.]}))
        with database_connection(self.path) as db:
            db.execute("DROP VIEW all_daily_bars")
            db.execute("INSERT INTO daily_bars SELECT * FROM crypto_daily_bars")
            db.execute("DROP TABLE crypto_daily_bars")
            db.execute("UPDATE securities SET instrument_type='etf',calendar='XNYS' WHERE symbol='BTC'")
            db.execute("UPDATE securities SET instrument_type=NULL,calendar=NULL WHERE symbol='BTC-USD'")
            db.execute("PRAGMA user_version=4")
        initialize_database(self.path)
        self.assertEqual(market.load(columns=["Symbol", "Close"]).rows(), [("BTC", 30.), ("BTC-USD", 60000.)])
        metadata, sessions_frame = market.readiness_inputs(["BTC", "BTC-USD"], day, day)
        self.assertEqual(metadata["BTC"]["calendar"], "XNYS")
        self.assertEqual(metadata["BTC-USD"]["calendar"], "CRYPTO_UTC")
        self.assertEqual(sessions_frame.height, 2)
        with database_connection(self.path, read_only=True) as db:
            self.assertEqual(db.execute("SELECT close FROM daily_bars").fetchone()[0], 30.)
            self.assertEqual(db.execute("SELECT close FROM crypto_daily_bars").fetchone()[0], 60000.)
        backup, = self.path.parent.glob("quant.db.v4-*.backup")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0], 2)

    def test_plan_and_audit_use_crypto_utc_not_xnys(self) -> None:
        days = [date(2026, 7, 3) + timedelta(days=i) for i in range(5)]  # includes weekend
        rows = []
        for index, day in enumerate(days):
            if day == date(2026, 7, 5):  # leave a UTC gap (Sunday)
                continue
            price = 3000 + index
            rows.append(
                {
                    "Date": day,
                    "Symbol": "ETH-USD",
                    "Open": price,
                    "High": price + 1,
                    "Low": price - 1,
                    "Close": price,
                    "Adjusted Close": price,
                    "Volume": 1000,
                }
            )
        MarketDataRepository(self.path).save(pl.DataFrame(rows))
        with database_connection(self.path) as db:
            db.execute(
                "INSERT INTO sync_coverage(symbol,requested_start,checked_at) VALUES (?,?,?)",
                ("ETH-USD", days[0].isoformat(), datetime.now(timezone.utc).isoformat()),
            )
        service = IngestionService(self.path)
        _, reasons = service.plan("ETH-USD", days[0], days[-1])
        self.assertIn("internal_gap", reasons)
        # XNYS would not treat Jul 4-5 the same way; crypto expects every UTC day.
        service._audit_gaps("ETH-USD", days[-1])
        with database_connection(self.path, read_only=True) as db:
            gaps = [
                row[0]
                for row in db.execute(
                    "SELECT session_date FROM data_issues WHERE symbol='ETH-USD' AND code='missing_session' AND resolved_at IS NULL"
                )
            ]
        self.assertIn(date(2026, 7, 5).isoformat(), gaps)

    def test_publish_sets_crypto_metadata_and_yahoo_provider_symbol(self) -> None:
        days = [date(2026, 8, 1) + timedelta(days=i) for i in range(3)]
        frame = bars(days, ["ETH-USD"])
        service = IngestionService(self.path, FakeProvider(frame))
        saved = service._publish("ETH-USD", frame, days[-1])
        self.assertGreater(saved, 0)
        with database_connection(self.path, read_only=True) as db:
            row = db.execute(
                "SELECT currency, calendar, instrument_type FROM securities WHERE symbol='ETH-USD'"
            ).fetchone()
            self.assertEqual(tuple(row), ("USD", "CRYPTO_UTC", "crypto"))
            provider_symbol = db.execute(
                "SELECT provider_symbol FROM provider_symbols p "
                "JOIN securities s ON s.id=p.security_id WHERE s.symbol='ETH-USD' AND provider='yahoo'"
            ).fetchone()[0]
        self.assertEqual(provider_symbol, "ETH-USD")
        stored = MarketDataRepository(self.path).load(["ETH-USD"])
        self.assertEqual(stored["Symbol"].unique().to_list(), ["ETH-USD"])


class ReviewExcludesCryptoTests(unittest.TestCase):
    def test_stock_review_omits_crypto_lots(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "quant.db"
            repo = UserDataRepository(path)
            as_of = date(2026, 11, 4)
            repo.apply_portfolio(
                PortfolioWrite(
                    importKey="mix",
                    expectedRevision=0,
                    effectiveDate="2026-10-01",
                    source="fixture",
                    reason="mixed",
                    actions=[
                        {"action": "account", "account": {"name": "Main"}},
                        {"action": "cash", "account": "Main", "amount": "100"},
                        {
                            "action": "add",
                            "lot": {
                                "symbol": "AAPL",
                                "account": "Main",
                                "quantity": "1",
                                "totalCost": "100",
                                "acquired": "2025-01-01",
                            },
                        },
                        {
                            "action": "add",
                            "lot": {
                                "symbol": "ETH-USD",
                                "account": "Main",
                                "quantity": "1",
                                "totalCost": "2000",
                                "acquired": "2025-01-01",
                            },
                        },
                    ],
                )
            )
            MarketDataRepository(path).save(
                pl.DataFrame(
                    {
                        "Date": [as_of - timedelta(days=1), as_of],
                        "Symbol": ["AAPL", "AAPL"],
                        "Close": [150.0, 160.0],
                        "Adjusted Close": [150.0, 160.0],
                        "High": [151.0, 161.0],
                        "Low": [149.0, 159.0],
                        "Volume": [1000, 1100],
                    }
                )
            )
            with database_connection(path) as db:
                db.execute("UPDATE securities SET currency='USD',calendar='XNYS' WHERE symbol='AAPL'")
            report, meta = build_review_report(database=path, as_of=as_of)
            self.assertIn("Omitted 1 crypto lot", "\n".join(meta["warnings"]))
            self.assertIn("AAPL", report)
            self.assertNotIn("| ETH-USD |", report)
            self.assertNotIn("Some lots lack", report)
            self.assertIn("| Main | 61.54% | $160.00 |", report)
            self.assertIn("Lots added: 1;", report)
            self.assertEqual(meta["accountValue"], 260)
            MarketDataRepository(path).save(bars([as_of], ["ETH-USD"]))
            self.assertEqual(build_review_report(database=path, as_of=as_of)[0], report)
            self.assertEqual(meta["lotCount"], 1)


if __name__ == "__main__":
    unittest.main()
