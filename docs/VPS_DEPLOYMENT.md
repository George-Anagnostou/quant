# Quant server on Linux

Run one systemd service under the non-login `quant` user. The unit serves
`quant.dashboard.hosted:app` on `127.0.0.1:8001`. Use a private HTTPS proxy
preserving Host, Origin and Authorization. Set `QUANT_ORIGIN` to the exact
HTTPS origin without a trailing slash. Optionally set `QUANT_PROXY_CLIENTS`
to a comma-separated IP list if the proxy overwrites X-Forwarded-For with
one address. Keep loopback private. Do not publish the development server.

The dashboard and `/api/alpha` authenticate one owner via HTTP Basic (`quant`)
or a bearer token. Both grant portfolio and research writes. Basic writes
require the configured Origin. Never give these credentials to an untrusted
agent. Store them in root-only files in `/etc/quant` and rotate by replacing
the files, restarting the service and updating clients. For the query CLI,
write `{"url":"https://quant.example.org","token":"..."}` to mode 0600
`~/.config/quant/client.json`. An explicit base URL bypasses stored credentials.

## Daily prices

Equities and ETFs use Alpaca `/v2/stocks/bars`, historical SIP, `1Day`.
For `/api/alpha/securities/{symbol}/bars`, `meta.priceBasis` describes the
OHLCV fields (`splitAdjusted` for Alpaca; `raw` for crypto). `adjustedClose`
is a separate field and includes dividend adjustments for equities.
For mixed equity and crypto responses, aggregate freshness is `unknown`;
use `quant query quality` for each symbol's own calendar and session.
The worker uses the XNYS session calendar and the existing 20:00 Eastern
settlement cutoff. It fetches split-adjusted OHLCV for valuation and matches
fully adjusted closes for returns by ticker and session. The underlying
Alpaca symbol is `BRK.B`, for example. Earlier Yahoo equity rows remain
queryable explicitly in storage; ordinary reads exclude them even during
backfill. There is no Yahoo equity fallback. Supported crypto pairs use
Yahoo charts on a UTC calendar. Optional Yahoo research and intraday
endpoints depend on yfinance connectivity. S&P membership uses Wikipedia.

Use paper credentials with historical SIP access. Quant calls only market
data endpoints at Alpaca; never supply a live brokerage key. The unit loads
`APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` as systemd credentials.
For rotation replace both root-only files and verify the API before restarting.
Restrict outbound traffic at the host or network boundary as needed; the
service unit limits socket binds but does not enforce a destination allowlist.

## Deploy from a fork

Use a Linux systemd host with `/usr/bin/python3.14`, Git, uv, curl, diff,
GNU coreutils and sudo. Use a clean checkout as an ordinary user, with
loopback port 8001 available. The build downloads and verifies two pinned chart scripts.
See [upgrades](UPGRADE.md) for an existing instance.

First check the build, service definitions, credential format and a temporary
SQLite database. This command requires no provider credentials or sudo, and
does not start a service or check the proxy:

```sh
uv run --locked quant deploy --check
```

Start the wizard at the root of your checkout:

```sh
uv run --locked quant deploy
~/.local/bin/quant status
```

1. On a new installation, select private Tailscale Serve if offered or enter
   your HTTPS origin, e.g. `https://quant.example.org`. To use your own proxy
   directly, specify `--origin https://quant.example.org`.
2. Review the target and confirm. The wizard builds as your user, then invokes
   sudo for the system changes. It refuses to overwrite conflicting installs.
3. Provide any missing Alpaca paper credentials at the hidden prompts.
   `/etc/quant` credentials take precedence over the environment variables
   `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`. The wizard checks historical
   SIP access in a temporary systemd service before creating the permanent
   `quant` account or interrupting a running instance.
4. The wizard enables the service, installs the CLI at `~/.local/bin/quant`,
   and verifies local readiness. Put `~/.local/bin` on your PATH if needed.
   Add `--yes` for unattended deployment with noninteractive sudo and all
   missing credentials supplied through the environment. A new unattended
   install also requires `--origin` and never configures a proxy.

Tailscale is optional. The wizard offers it only on a connected host with
an unused Serve port 8444. If selected, it publishes the loopback server
privately after local readiness, then checks HTTPS from the server. Grant
TCP 8444 to the intended clients in your tailnet policy and test from a
second device. The wizard never edits access rules or enables Funnel.

The installer generates independent owner credentials. The operator's
`~/.config/quant/` contains `web-password` (browser username `quant`),
`client.json` (loopback) and `remote.json` (HTTPS). Keep them private.
If you chose your own proxy, configure it separately
to forward `/` to `http://127.0.0.1:8001` and verify the remote path:

```sh
QUANT_CLIENT_CONFIG="$HOME/.config/quant/remote.json" ~/.local/bin/quant status
```

See [status checks](STATUS.md) for command and HTTP semantics.
Root owns `/opt/quant/releases` and
`/opt/quant/current`. Preserve `/var/lib/quant/quant.db` and adjacent frozen
artifacts. Verified online SQLite backups run daily at 05:00 UTC under
`/var/lib/quant-backup`. They share the service UID and disk. Arrange separate
encrypted off-host backups including artifacts, check space and test restores.
