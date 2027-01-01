#!/bin/bash
# First installation only. Build and snapshot must be prepared unprivileged.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
cd "$(dirname "$0")"
stage=${1:?staging directory}
release=${2:?release identifier}
[[ $EUID == 0 && $stage == /* && $release =~ ^[a-f0-9]{12}$ ]]
[[ -f $stage/quant.db && -f $stage/server.env && -x $stage/runtime/bin/python ]]
for path in /opt/quant /var/lib/quant /var/lib/quant-backup /etc/quant \
    /etc/systemd/system/quant{.service,-backup.service,-backup.timer}; do
    if [[ -e $path || -L $path ]]; then echo "Already exists: $path" >&2; exit 1; fi
done
if getent passwd quant || getent group quant; then exit 1; fi
[[ -z $(ss -H -ltn 'sport = :8001') ]]
# Probe from a root-owned staging directory using a transient service account.
# A mistyped provider key must not leave an installation that blocks a retry.
candidate=$(mktemp -d /opt/.quant-stage.XXXXXXXX)
trap 'rm -rf -- "$candidate"' EXIT
chmod 0755 "$candidate"
cp -R --no-dereference "$stage/runtime" "$candidate/runtime"
chmod -R u=rwX,go=rX "$candidate/runtime"
source ./alpaca.sh
configure_alpaca "$candidate/runtime" fresh
install -m 0600 "$stage"/{server.env,api-token,web-password} /etc/quant/
useradd --system --user-group --home-dir /var/lib/quant --shell /usr/sbin/nologin quant
install -d -m 0755 /opt/quant /opt/quant/releases
mv "$candidate/runtime" "/opt/quant/releases/$release"
ln -s "releases/$release" /opt/quant/current
install -d -o quant -g quant -m 0700 /var/lib/quant
install -o quant -g quant -m 0600 "$stage/quant.db" /var/lib/quant/quant.db
install -m 0644 quant.service quant-backup.service quant-backup.timer /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/quant{.service,-backup.service,-backup.timer}
systemctl daemon-reload
systemctl enable --now quant.service quant-backup.timer
systemctl start quant-backup.service
[[ $(systemctl show -p User --value quant.service) == quant ]]
