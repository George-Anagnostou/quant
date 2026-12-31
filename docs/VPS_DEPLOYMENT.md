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

## Fresh installation

Use systemd, `/usr/bin/python3.14`, uv, curl and GNU coreutils. Build on the
target OS from a clean checkout. The build downloads and verifies two pinned
chart scripts for local serving. See [upgrades](UPGRADE.md) for existing hosts.

```sh
umask 077
stage=$(mktemp -d)
bash deploy/build.sh "$stage/runtime"
printf 'QUANT_ORIGIN=https://quant.example.org\n' > "$stage/server.env"
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$stage/api-token"
python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > "$stage/web-password"
"$stage/runtime/bin/python" -I -B -c 'import sys; from pathlib import Path; from quant.database import initialize_database; initialize_database(Path(sys.argv[1]))' "$stage/quant.db"
sudo bash deploy/install-system.sh "$stage" "$(git rev-parse --short=12 HEAD)"
```

Replace the example origin first. Securely store credentials and remove the
private stage after verification. For upgrades configure the operator's
`~/.config/quant/client.json` with the loopback URL `http://127.0.0.1:8001`
and `~/.config/quant/remote.json` with the HTTPS origin, both mode 0600,
using the same API token. Root owns `/opt/quant/releases` and
`/opt/quant/current`. Preserve `/var/lib/quant/quant.db` and adjacent frozen
artifacts. Verified online SQLite backups run daily at 05:00 UTC under
`/var/lib/quant-backup`. They share the service UID and disk. Arrange separate
encrypted off-host backups including artifacts, check space and test restores.
