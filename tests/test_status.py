import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from quant.calendars import latest_completed_session
from quant.cli import main
from quant.dashboard import api_alpha, server
from quant.dashboard.services import DashboardService
from quant.database import database_connection, initialize_database
from quant.market_store import MarketDataRepository
from quant.status import ServerStatus
from tests.test_dashboard_api_alpha import _asgi_get


class StatusTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.db"
        self.worker = Mock()
        self.worker.thread.is_alive.return_value = True
        self.status = ServerStatus(self.path, self.worker)

    def test_live_without_database_but_not_ready(self):
        service = DashboardService(
            market_repository=MarketDataRepository(self.path, read_only=True)
        )
        with patch.object(api_alpha, "_service", service):
            self.assertEqual(_asgi_get(server.app, "/api/alpha/health")[0], 200)
            with self.assertLogs("quant.dashboard.api_alpha", "ERROR"):
                self.assertEqual(_asgi_get(server.app, "/api/alpha/ready")[0], 503)
                self.assertEqual(_asgi_get(server.app, "/api/alpha/status")[0], 503)
            self.assertFalse(self.path.exists())
            initialize_database(self.path)
            self.assertEqual(_asgi_get(server.app, "/api/alpha/ready")[0], 200)
            code, response = _asgi_get(server.app, "/api/alpha/status")
            self.assertEqual(code, 200)
            self.assertEqual(response["data"]["worker"]["status"], "disabled")
            self.assertNotIn(str(self.path), json.dumps(response))

    def test_worker_states_and_historical_heartbeat(self):
        initialize_database(self.path)
        self.assertEqual(self.status.snapshot()["status"], "starting")
        with database_connection(self.path) as db:
            db.execute(
                "INSERT INTO worker_status VALUES ('ingestion_worker',?,'ok','{}')",
                ((self.status.started_at - timedelta(seconds=1)).isoformat(),),
            )
        self.assertIsNone(self.status.snapshot()["worker"]["heartbeatAgeSeconds"])
        with database_connection(self.path) as db:
            db.execute(
                "INSERT INTO ingestion_runs VALUES ('r',?,NULL,'running','remote')",
                (self.status.started_at.isoformat(),),
            )
            db.execute("""INSERT INTO ingestion_jobs(run_id,symbol,start_date,reasons,status)
                          VALUES ('r','SPY','2026-01-01','[]','pending')""")
        result = self.status.snapshot()
        self.assertEqual(result["status"], "syncing")
        self.assertEqual(result["lastRun"]["jobs"], {"pending": 1})
        self.status.started -= 601
        self.assertEqual(self.status.snapshot()["worker"]["status"], "overdue")
        self.worker.thread.is_alive.return_value = False
        self.assertEqual(self.status.snapshot()["status"], "degraded")

    def test_feed_checks_and_issue_counts(self):
        initialize_database(self.path)
        now = datetime.now(timezone.utc)
        with database_connection(self.path) as db:
            for name, calendar in (
                ("equity_daily", "XNYS"),
                ("crypto_daily", "CRYPTO_UTC"),
            ):
                detail = {
                    "expectedSession": latest_completed_session(
                        now, calendar
                    ).isoformat(),
                    "trackedSymbols": 1,
                    "staleSymbols": 0,
                }
                db.execute(
                    "INSERT INTO worker_status VALUES (?,?,'ok',?)",
                    (name, now.isoformat(), json.dumps(detail)),
                )
            db.execute(
                "INSERT INTO worker_status VALUES ('ingestion_worker',?,'ok','{}')",
                (now.isoformat(),),
            )
        self.assertEqual(self.status.snapshot()["status"], "ok")
        with database_connection(self.path) as db:
            db.execute(
                "INSERT INTO data_issues VALUES ('SPY','missing_session','','','',NULL,'')"
            )
            db.execute("UPDATE worker_status SET detail='{}' WHERE name='crypto_daily'")
        result = self.status.snapshot()
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["openIssues"], {"missing_session": 1})
        self.assertEqual(result["feeds"]["crypto_daily"]["status"], "pending")

    @patch("quant.query_cli.ApiClient")
    def test_human_and_json_use_the_same_endpoint(self, client):
        initialize_database(self.path)
        data = self.status.snapshot()
        client.return_value.request.return_value = {"data": data}
        with redirect_stdout(StringIO()) as output:
            main(["status"])
        self.assertIn("Worker: starting", output.getvalue())
        client.return_value.request.assert_called_once_with("GET", "status")
        data["status"] = "degraded"
        with (
            redirect_stdout(StringIO()) as output,
            self.assertRaises(SystemExit) as error,
        ):
            main(["status", "--json"])
        self.assertEqual(error.exception.code, 1)
        self.assertEqual(json.loads(output.getvalue())["data"], data)
        with redirect_stdout(StringIO()) as output:
            main(["query", "coverage", "SPY"])
        self.assertEqual(client.return_value.request.call_args.args[1], "data/status")
