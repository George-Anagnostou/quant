# Upgrading Quant on Linux

## Routine updates

From the root of the trusted checkout on the server, as the installing user:

```sh
quant update --check
quant update
```

`quant update` compares the installed release and local Git HEAD with the
default branch advertised by `origin`. Forks follow their own remote. Review
the remote before approving: its code will run locally and the deployment
helper will run with sudo. The standalone remote query client cannot upgrade a host.

- `--check` fetches Git objects for ancestry checks without moving refs,
  changing files, building, calling providers or requesting sudo. Add `--json`
  for `installed`, `checkout`, `branch`, `target`, `checkoutBehind` and
  `updateAvailable`. A successful check exits 0 in either state.
- Applying an update refreshes the tracking ref, asks for confirmation,
  fast-forwards the checkout and launches the selected commit's deployment
  wizard with its locked dependencies. Use `--yes` only with noninteractive
  Git access, sudo and provider credentials. No scheduled updater is installed.
- A current installation repeats verification without reinstalling. A checkout
  ahead of the installation still deploys, so a failed build or provider probe
  can be retried with `quant update`. A failed activation requires inspection
  of the systemd units before retrying. Git changes are never reset automatically.
- Use a full clone on the remote default branch. Dirty, detached, divergent or
  missing history blocks updates. The target must descend from both the local
  HEAD and installed release. No automatic downgrade or remote switching.

If your installed CLI predates `update`, bootstrap once from the default branch:

```sh
git pull --ff-only
uv run --locked quant update
```

## Deploy a selected checkout

Use the wizard directly to deploy a reviewed local commit or test a build:

```sh
cd /path/to/quant
uv run --locked quant deploy --check
uv run --locked quant deploy
```

The wizard detects `/opt/quant/current` and preserves the HTTPS origin, proxy
routes, operator credentials, provider keys and database. Running it again on
the installed revision repeats verification without reinstalling. Use the checkout's CLI via `uv`
so upgrades run the new wizard even when the installed CLI is older.

The check builds the release and verifies units without contacting Alpaca.
The upgrade prompts for confirmation, sudo and any missing Alpaca **paper account**
credentials. Enter these only in the local terminal. The installer runs a
historical SIP probe as `quant` before stopping the existing service. A bad
key, missing entitlement or missing latest SPY session blocks activation.
If another deployment changes the active release during the build, the
wizard stops before interrupting it. Review the new release before retrying.

The installer stops the timer and service, runs a verified backup, replaces
the release and starts the full dashboard and worker on the same listener.
Verification checks the service and timer independently, then confirms that
both loopback and private HTTPS report the selected Git revision.
No automatic rollback. On failure inspect `journalctl -u quant -u quant-backup`
and `systemctl status quant quant-backup.timer`. Preserve state and backups.
The installer refuses to overwrite installed revisions.

Keep the existing private HTTPS route restricted to authorized devices.
No public listener or direct grant to port 8001 is needed. The browser
username is `quant`; retain the existing password. The browser
and API token now both authorize owner writes. Rotate any shared credentials
before upgrading. See [deployment details](VPS_DEPLOYMENT.md).

```sh
quant status
quant query ready
quant query request capabilities
quant data status SPY AAPL BTC-USD
quant query quotes SPY AAPL
```

[Status](STATUS.md) includes ingestion progress. Allow time for the first backfill before checking
quotes. Look for `alpaca` on SPY and AAPL and `yahoo` on BTC-USD.

To install the Python 3.10+ standard-library query client remotely, replace
`operator@host` with the service operator's SSH destination:

```sh
umask 077
mkdir -p ~/.config/quant ~/.local/bin
scp operator@host:/opt/quant/current/bin/quant-client ~/.local/bin/quant
scp operator@host:.config/quant/remote.json ~/.config/quant/client.json
chmod 700 ~/.local/bin/quant
chmod 600 ~/.config/quant/client.json
~/.local/bin/quant status
```
