"""Read-only operational state. Never contact providers from a probe."""

import json
import sqlite3
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from quant.calendars import latest_completed_session
from quant.crypto_assets import CRYPTO_CALENDAR
from quant.database import SCHEMA_VERSION, database_connection


def check_ready(path):
    with database_connection(path, read_only=True) as db:
        db.execute("PRAGMA busy_timeout=1000")
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise sqlite3.DatabaseError("Unsupported database schema")
        db.execute("SELECT symbol FROM all_daily_bars LIMIT 1").fetchone()
        db.execute("SELECT status FROM worker_status LIMIT 1").fetchone()


class ServerStatus:
    def __init__(self, path, worker=None):
        self.path = path
        self.worker = worker
        self.started = time.monotonic()
        self.started_at = datetime.now(timezone.utc)
        self.version = version("quant")
        revision = Path(__file__).with_name("REVISION")
        self.revision = (
            revision.read_text().strip() if revision.exists() else "development"
        )

    def snapshot(self):
        check_ready(self.path)
        with database_connection(self.path, read_only=True) as db:
            db.execute("PRAGMA busy_timeout=1000")
            db.execute("BEGIN")
            states = {
                row["name"]: row for row in db.execute("SELECT * FROM worker_status")
            }
            issues = dict(
                db.execute(
                    "SELECT code, COUNT(*) FROM data_issues WHERE resolved_at IS NULL GROUP BY code"
                )
            )
            queued = db.execute(
                """SELECT COUNT(*) FROM records r WHERE kind='sync_request'
                   AND NOT EXISTS (SELECT 1 FROM ingestion_runs i WHERE i.id=r.id)"""
            ).fetchone()[0]
            last = db.execute(
                "SELECT id,status,started_at,finished_at FROM ingestion_runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            run = None
            if last:
                jobs = dict(
                    db.execute(
                        "SELECT status,COUNT(*) FROM ingestion_jobs WHERE run_id=? GROUP BY status",
                        (last["id"],),
                    )
                )
                run = {
                    "id": last["id"],
                    "status": last["status"],
                    "jobs": jobs,
                    "startedAt": last["started_at"],
                    "finishedAt": last["finished_at"],
                }

        now = datetime.now(timezone.utc)
        heartbeat = states.get("ingestion_worker")
        checked = datetime.fromisoformat(heartbeat["checked_at"]) if heartbeat else None
        if checked and checked < self.started_at:
            checked = None
        age = max(0, int((now - checked).total_seconds())) if checked else None
        uptime = int(time.monotonic() - self.started)
        if self.worker is None:
            worker = "disabled"
        elif not self.worker.thread.is_alive():
            worker = "stopped"
        elif (age if age is not None else uptime) > 600:
            worker = "overdue"
        elif run and run["status"] == "running":
            worker = "syncing"
        else:
            worker = heartbeat["status"] if checked else "starting"

        feeds = {}
        for name, calendar in (
            ("equity_daily", "XNYS"),
            ("crypto_daily", CRYPTO_CALENDAR),
        ):
            row = states.get(name)
            detail = json.loads(row["detail"]) if row else {}
            expected = latest_completed_session(now, calendar).isoformat()
            state = row["status"] if row else "unknown"
            if state in {"ok", "warning"} and detail.get("expectedSession") != expected:
                state = "pending"
            feeds[name] = {
                "status": state,
                "checkedAt": row["checked_at"] if row else None,
                "expectedSession": expected,
                "checkedSession": detail.get("expectedSession"),
                "trackedSymbols": detail.get("trackedSymbols"),
                "staleSymbols": detail.get("staleSymbols"),
            }
        if worker in {"stopped", "error", "overdue"}:
            overall = "degraded"
        elif worker in {"starting", "syncing"}:
            overall = worker
        elif self.worker and (
            issues
            or any(f["status"] != "ok" for f in feeds.values())
            or (run and run["status"] != "complete")
        ):
            overall = "warning"
        else:
            overall = "ok"
        return {
            "status": overall,
            "version": self.version,
            "revision": self.revision,
            "uptimeSeconds": uptime,
            "database": "ready",
            "schemaVersion": SCHEMA_VERSION,
            "worker": {
                "status": worker,
                "heartbeatAgeSeconds": age if self.worker else None,
            },
            "queuedRequests": queued,
            "lastRun": run,
            "feeds": feeds,
            "openIssues": issues,
        }
