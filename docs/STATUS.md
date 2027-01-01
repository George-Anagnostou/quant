# Checking Quant

Use `quant status` locally or from the remote client. Both query the running
server over HTTP. For structured output use `quant status --json`. The client
does not read SQLite or depend on a shell on the server.

| Question | CLI | HTTP GET |
|---|---|---|
| Can the API answer? | `quant query health` | `/api/alpha/health` |
| Is the database readable with the expected schema? | `quant query ready` | `/api/alpha/ready` |
| Is background ingestion working? | `quant status` | `/api/alpha/status` |
| How much history is stored? | `quant query coverage SPY` | `/api/alpha/data/status?symbols=SPY` |
| Which securities are stale? | `quant query quality` | `/api/alpha/data/quality` |
| Which issues are still open? | `quant query gaps` | `/api/alpha/data/gaps` |

Hosted routes require authentication, even on loopback. Liveness never queries
storage. Readiness and status return HTTP 503 if the store cannot be read.
An empty initialized database is ready. Neither provider access nor a completed
backfill is required to serve existing observations. Probes never start a sync.

`quant status` includes release, process uptime, schema, worker heartbeat,
queued requests, latest run progress, issue counts, and the most recent equity
and crypto checks. These are recorded outcomes, not live connectivity tests.
Feed checks report the last **checked** session separately from the currently
**expected** session. `pending` means the latest check is behind the calendar.
Use `quant query quality` for individual symbols.

`starting` and `syncing` indicate work in progress. A `warning` can reflect
open historical issues even when all prices are current. A worker that exits,
reports an error, or goes more than ten minutes without a completed loop
produces `degraded`. A long backfill can exceed this threshold; check whether
the completed job count is advancing before restarting anything.
`--no-sync` intentionally reports the worker as `disabled`.

`quant status` and `quant status --json` exit 1 for `degraded`, 0 for other
successful responses. `quant query status` returns the same JSON with standard
query exit codes. HTTP 200 means the status request succeeded; inspect
`data.status` for the result. For process-level troubleshooting on Linux use
`systemctl status quant.service` and `journalctl -u quant.service -n 50`.
