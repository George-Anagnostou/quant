#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
cd "$(dirname "$0")"
runtime=${1:?missing runtime}
release=${2:?missing revision}
[[ $EUID == 0 && $runtime == /* && $release =~ ^[a-f0-9]{12}$ ]]
target=/opt/quant/releases/$release
[[ ! -e $target && ! -L $target && -L /opt/quant/current ]]
[[ -x $runtime/bin/python && -s /var/lib/quant/quant.db ]]
for file in /etc/quant/{api-token,web-password,server.env}; do [[ -s $file ]]; done
systemctl is-active --quiet quant.service
[[ $(systemctl show -p User --value quant.service) == quant ]]
source ./alpaca.sh
trap 'rm -rf -- "$target"' EXIT
cp -R --no-dereference "$runtime" "$target"
chmod -R u=rwX,go=rX "$target"
runuser -u quant -- "$target/bin/python" -I -B -c 'import quant.dashboard.hosted'
systemd-analyze verify "$PWD/quant.service"
configure_alpaca "$target"
trap - EXIT
ln -s "releases/$release" "/opt/quant/.next-$release"
trap 'echo "Cutover failed. Check quant.service and the backup timer before continuing. No automatic rollback." >&2' ERR
systemctl stop quant-backup.timer
systemctl disable --now quant.service
systemctl start quant-backup.service
[[ $(systemctl show -p Result --value quant-backup.service) == success ]]
install -m 0644 quant.service quant-backup.service quant-backup.timer /etc/systemd/system/
mv -Tf "/opt/quant/.next-$release" /opt/quant/current
systemctl daemon-reload
systemctl enable --now quant.service quant-backup.timer
