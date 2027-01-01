# Quant

Quant is a local investment research engine for external agents. SQLite preserves
market and portfolio data, Polars performs financial calculations, and FastAPI
provides one contract shared by the CLI and dashboard. Agents investigate and
interpret results without implementing their own financial calculation path.

## Quick start

After cloning your fork, run this from the repository root with
[uv](https://docs.astral.sh/uv/) on Linux or macOS:

```sh
uv run --locked quant serve --no-sync
```

Open <http://127.0.0.1:8001/>. This creates an empty development database.
No provider keys, administrator privileges or system services are needed.
In another terminal, from the same checkout:

```sh
uv run --locked quant status
uv run --locked quant query capabilities
```

Expect `Worker: disabled` and no prices. To populate the cache, stop the
server, supply `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` from an Alpaca
paper account in your environment, then run `uv run --locked quant serve`.
The initial download continues in the background. Never publish this
unauthenticated development listener or share its database with a running service.

For a dedicated **Linux server** with authentication, run the deployment wizard
from the checkout as a regular user:

```sh
uv run --locked quant deploy
```

The same command installs or upgrades Quant. It reuses stored keys, prompts
privately for missing Alpaca paper credentials, and offers Tailscale Serve
when available. Use `quant deploy --check` to validate a build without sudo.
For subsequent updates, run `quant update --check` and `quant update` from
your clean checkout. Updates follow your fork's default branch on `origin`.
See [installation requirements](docs/VPS_DEPLOYMENT.md), [upgrades](docs/UPGRADE.md)
and [status checks](docs/STATUS.md).

## Design principles

Quant is a toolbox for humans and agents. Keep its vocabulary broad and
each operation small. A new workflow should first try composing existing
operations. Keep orchestration and interpretation outside the calculation
engine. The CLI, browser and future agent adapters share the same services.

- Separate acquisition, storage, calculation and presentation. Reads never
  silently download data. Explicit jobs can fetch or refresh observations.
- Give machine clients stable, documented inputs, structured output, meaningful
  exit codes and diagnostics on stderr. Keep menus optional.
- Preserve observation dates, retrieval times, sources, assumptions and
  warnings. Return durable handles for saved work; a live query alone is
  insufficient for replay. Test calculations with frozen inputs.
- Narrow deployment permissions independently of the tool catalog. A new
  command does not automatically become a network endpoint.

## Development options

Python 3.14 is pinned in `.python-version`. The server listens at
http://127.0.0.1:8001. It serves stored data while a single background worker
synchronizes Alpaca historical SIP equities and Yahoo crypto. Supply
`APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` for development, using a paper account.
`--no-sync` disables all scheduled ingestion;
`--database PATH` selects an isolated store. An optional `--horizon YYYY-MM-DD`
overrides the defaults of ten years for personal symbols/benchmarks and five years
for the current S&P universe. Other options are `--host`, `--port`, and
`--batch-size` (1–100).

Keep the server on loopback. The current identity is `local-admin`; new durable
write endpoints enforce loopback access and same-origin browser requests.
When using a development server, set `QUANT_API_BASE_URL=http://127.0.0.1:8001/api/alpha`
to bypass the hosted client configuration.
For the supported single-host, private VPS setup, see
[the deployment guide](docs/VPS_DEPLOYMENT.md).

## Agent workflow

```sh
uv run quant query capabilities
uv run quant query quality
uv run quant query gaps
uv run quant query quotes AAPL MSFT
uv run quant query risk AAPL MSFT --period 1y --benchmark SPY
uv run quant query request portfolio/snapshots --method POST --json-file snapshot.json
uv run quant query request research/runs --method POST --json-file run.json
uv run quant query request research/runs/RUN_ID/replay
```

Follow [the complete external-agent workflow](docs/AGENT_WORKFLOW.md) for snapshot
formats, research runs, evidence references, reports, fundamentals, ETF holdings,
ledger reconciliation, scenarios, experiments, and evaluation.

`quant query` is a thin JSON API client. It never reads SQLite, calls providers,
or computes financial results. `quant data status` is an alias for the same API
coverage query. `quant query request` provides all additional alpha resources
through GET or explicit POST; `--json-file -` reads a JSON body from stdin.
Global `--base-url`, `--timeout`, and `--pretty` options also work after commands.
Environment equivalents are `QUANT_API_BASE_URL` and `QUANT_API_TIMEOUT`.

Success responses contain `data`, `meta`, and `warnings`. Errors go to stderr as
`{"ok":false,"error":...}`. Exit codes: 2 invalid input/configuration, 3 transport,
4 timeout, 5 API 4xx, 6 API 5xx, 7 invalid response, 130 interruption. Unknown and
repeated query options, non-finite JSON, duplicate JSON keys in CLI input/output,
redirects, and oversized CLI responses are rejected.

## Portfolio operations

Use [the portfolio agent guide](docs/PORTFOLIO_AGENT_GUIDE.md) for the lot/account
model, JSON examples, safe intake prompt, and transaction/correction conventions.

```sh
uv run quant portfolio show --pretty
uv run quant portfolio schema --pretty
uv run quant portfolio preview --json-file portfolio.json --pretty
uv run quant portfolio apply --json-file portfolio.json --pretty
uv run quant portfolio history --pretty
```

`quant review` reads the local database and writes a Markdown report for stocks,
ETFs and USD cash. It defaults to the last completed XNYS session and
`data/reports/review-<date>.md`. The optional date bounds both valuation and
the one-month current-share risk backcast; it cannot reconstruct past holdings.

```sh
uv run quant review --pretty
uv run quant review --date 2026-11-04 --output data/reports/november.md
```

See [portfolio analytics and transactions](docs/PORTFOLIO_ANALYTICS.md) for ticker
valuation, transaction imports, daily NAV, actual account risk, and tax-lot scenarios.

```sh
uv run quant query portfolio-analysis --pretty
uv run quant portfolio transactions --pretty
uv run quant portfolio performance NAV_RECORD_ID --pretty
```

The dashboard opens on Positions. Watchlists are removed; owned assets and
evidence-backed investment candidates have separate roles.

## API

- `/` is the existing dashboard; legacy analysis routes remain available; watchlist routes have been removed.
- `/api/alpha/openapi.json` documents the agent contract and write request schemas.
- `/api/alpha/capabilities` describes methods, conventions, features, and limits.
- `/api/alpha/data/quality` and `/data/gaps` explain stored data readiness.
- `/api/alpha/portfolio/snapshots` imports dated account observations.
- `/api/alpha/research/runs` freezes data and calculations for repeatable research.
- `/api/alpha/research/records/{kind}/{id}` retrieves retained records.

All analytical GETs, including legacy dashboard analytics, read stored data.
Legacy `refresh` flags no longer trigger market downloads. Explicit transient
research routes remain provider-backed. POST `/research/live/profile` also reports
cache age and stale fallback. Explicit POST `/research/sec` ingests SEC evidence;
configure `QUANT_SEC_USER_AGENT` with an identifying name and contact email.

## Data and financial conventions

The hosted service owns `/var/lib/quant/quant.db`. Development commands default
to a separate `data/quant.db`. Schemas v1 through v4 upgrade non-destructively to v5 with a
verified pre-migration backup. Unknown/unversioned database layouts are not
silently converted. SQLite uses WAL, foreign keys, short transactions, and
provider-separated bars. Online backups use SQLite's backup interface and verify
integrity and foreign keys. To back up the hosted service, run
`sudo systemctl start quant-backup.service` on the host. For development use:

```sh
uv run quant data backup --destination /absolute/path/quant-backup.db
```

Research-run copies in `data/artifacts/` are immutable evidence artifacts. Preserve
that directory alongside the database for replay. Runs include calculation source
and its digest; replay rejects a changed source revision instead of silently
using different financial methods. Backups and artifacts have no automatic deletion
policy; monitor disk use and archive them deliberately.

New returns, rates, and weights use fractions; existing screener scores use 0–100.
Risk uses 252 sessions and zero risk-free rate. Current-holding history is a
hypothetical backcast; actual ledger performance is separately gated on declared
completeness, daily valuation, and reconciliation. Cash flows and ledger events
are treated as end-of-day. See the workflow for limitations, including split
adjustments and conservative money-weighted-return availability.

The built-in XNYS calendar covers 2010–2030 and uses conservative 20:00 Eastern
provider availability. `BTC-USD`, `ETH-USD` and `SOL-USD` sync separately after
each UTC midnight, including weekends. Bare `BTC` and `ETH` remain equity/ETF
tickers. `PSOL-USD` is reserved without a price source. The worker stores crypto
observations in `crypto_daily_bars` alongside the equity `daily_bars` table in
the same database. Both retain provider, session date and retrieval timestamp,
and share backup, coverage and bar queries. `quant query quality` exposes the
`crypto_daily` and `equity_daily` statuses separately. Joint research risk and
reconciled account performance still require verified USD/XNYS securities.

## Tests

```sh
uv run python -m unittest discover -s tests
```

Tests use temporary storage and mock provider boundaries. No linter, formatter,
or type checker is configured. See [the delivery status](docs/DATA_PIPELINE_ROADMAP.md)
and [API notes](docs/API_EXPANSION_PLAN.md) for implemented boundaries and future work.
The [development log](docs/DEVELOPMENT_LOG.md) records what changed, why, validation,
and remaining limitations.
