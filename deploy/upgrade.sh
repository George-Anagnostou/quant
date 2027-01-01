#!/bin/bash
# Upgrade an existing system installation in place. Run as the operator.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $EUID != 0 && -z $(git status --porcelain) ]]
[[ $# == 0 || ( $# == 1 && $1 == --check ) ]]
release=$(git rev-parse --short=12 HEAD)
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
systemctl is-active --quiet quant.service
systemctl is-enabled --quiet quant-backup.timer
[[ -L /opt/quant/current && -f $HOME/.config/quant/client.json && -f $HOME/.config/quant/remote.json ]]
unset QUANT_API_BASE_URL QUANT_CLIENT_CONFIG
bash deploy/build.sh "$stage/runtime"
"$stage/runtime/bin/python" -I -B - <<'PY'
import os
from pathlib import Path
from quant.query_cli import client_config

local = client_config(None, 30)
os.environ["QUANT_CLIENT_CONFIG"] = str(Path.home() / ".config/quant/remote.json")
remote = client_config(None, 30)
if (local.normalized_base_url != "http://127.0.0.1:8001/api/alpha"
        or not remote.base_url.startswith("https://") or local.token != remote.token):
    raise SystemExit("Check local and remote client settings before upgrading.")
PY
systemd-analyze verify deploy/quant.service deploy/quant-backup.{service,timer}
if [[ ${1:-} == --check ]]; then
    echo "Release $release built; no service changes."
    exit 0
fi
sudo /bin/bash "$PWD/deploy/activate.sh" "$stage/runtime" "$release"
trap 'echo "Release installed but verification failed. Inspect journalctl -u quant.service." >&2' ERR
client=/opt/quant/current/bin/quant
for _ in {1..30}; do
    if "$client" query ready >/dev/null 2>&1; then break; fi
    sleep 1
done
"$client" query ready
"$client" status
"$client" query request capabilities >/dev/null
QUANT_CLIENT_CONFIG="$HOME/.config/quant/remote.json" "$client" query ready
systemctl is-active quant.service quant-backup.timer
echo "Quant $release verified locally and over HTTPS."
