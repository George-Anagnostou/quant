#!/bin/bash
# Fresh Linux installation. The operator owns the client; systemd owns the server.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
die() { echo "Quant: $*" >&2; exit 1; }
[[ $EUID != 0 ]] || die "Run as your normal user. Installation invokes sudo when needed."
[[ $# == 1 ]] || die "Usage: bash deploy/setup.sh --check | https://quant.example.org"
for tool in git uv curl sha256sum systemd-analyze; do
    command -v "$tool" >/dev/null || die "Missing prerequisite: $tool"
done
[[ -x /usr/bin/python3.14 ]] || die "Install system Python 3.14, or use uv run quant serve --no-sync for local development."
release=$(git rev-parse --short=12 HEAD)
config="$HOME/.config/quant"
cli="$HOME/.local/bin/quant"
origin=$1
if [[ $origin == --check ]]; then
    origin=https://quant.example.org
else
    [[ -z $(git status --porcelain) ]] || die "Commit or set aside local changes first."
    for tool in sudo systemd-run ss; do
        command -v "$tool" >/dev/null || die "Missing prerequisite: $tool"
    done
    [[ -d /run/systemd/system ]] || die "A running systemd host is required."
    for path in /opt/quant /etc/quant /var/lib/quant "$cli" "$config"; do
        [[ ! -e $path && ! -L $path ]] || die "$path already exists. For upgrades use deploy/upgrade.sh."
    done
    [[ -z $(ss -H -ltn 'sport = :8001') ]] || die "TCP port 8001 is in use."
fi

stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
/usr/bin/python3.14 -I - "$stage" "$origin" <<'PY'
import json, re, secrets, sys
from pathlib import Path
from urllib.parse import urlsplit

stage, origin = Path(sys.argv[1]), sys.argv[2]
if not re.fullmatch(r"https://[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]+)?", origin):
    sys.exit("Use an HTTPS hostname with optional port, without a path or trailing slash.")
try:
    if urlsplit(origin).port == 0:
        raise ValueError
except ValueError:
    sys.exit("Invalid HTTPS port.")
token = secrets.token_urlsafe(32)
(stage/"api-token").write_text(token + "\n")
(stage/"web-password").write_text(secrets.token_urlsafe(24) + "\n")
(stage/"server.env").write_text(f"QUANT_ORIGIN={origin}\n")
for name, url in (("client", "http://127.0.0.1:8001"), ("remote", origin)):
    (stage/f"{name}.json").write_text(json.dumps({"url": url, "token": token}) + "\n")
PY
bash deploy/build.sh "$stage/runtime"
for unit in quant.service quant-backup.service quant-backup.timer; do
    sed "s|/opt/quant/current|$stage/runtime|g" "deploy/$unit" > "$stage/$unit"
done
systemd-analyze verify "$stage"/quant{.service,-backup.service,-backup.timer}
CREDENTIALS_DIRECTORY="$stage" QUANT_ORIGIN="$origin" QUANT_LOCAL_HOST=127.0.0.1:8001 \
    "$stage/runtime/bin/python" -I -B - "$stage/quant.db" <<'PY'
import sys
from pathlib import Path
from quant.dashboard.hosted import configuration
from quant.database import initialize_database
from quant.status import ServerStatus
configuration()
path = Path(sys.argv[1])
initialize_database(path)
print("Staged database:", ServerStatus(path).snapshot()["database"])
PY
if [[ $1 == --check ]]; then
    echo "Build and staging checks passed. No services changed or provider keys needed."
    exit 0
fi

sudo -v
mkdir -p "$HOME/.config" "$HOME/.local/bin"
trap 'die "Installation interrupted. Inspect /etc/quant and systemctl status quant.service before retrying."' ERR
sudo /bin/bash "$PWD/deploy/install-system.sh" "$stage" "$release"
mkdir -m 0700 "$config"
install -m 0600 "$stage"/{client.json,remote.json,web-password} "$config/"
ln -s /opt/quant/current/bin/quant "$cli"
unset QUANT_API_BASE_URL QUANT_CLIENT_CONFIG
for _ in {1..30}; do
    if "$cli" query ready >/dev/null 2>&1; then break; fi
    sleep 1
done
"$cli" query ready >/dev/null
trap - ERR
echo "Quant $release is ready on 127.0.0.1:8001. Browser user: quant. Password file: $config/web-password"
echo "Configure your private HTTPS proxy at $origin and verify with:"
echo "QUANT_CLIENT_CONFIG=\"\$HOME/.config/quant/remote.json\" ~/.local/bin/quant status"
"$cli" status
