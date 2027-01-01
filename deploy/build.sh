#!/bin/bash
# Build as an ordinary user on the target OS. Use system Python, never a home shim.
set -euo pipefail
cd "$(dirname "$0")/.."
target=${1:?absolute output directory required}
[[ $EUID != 0 && $target == /* && ! -e $target ]]
UV_PROJECT_ENVIRONMENT="$target" uv sync --quiet --locked --no-editable --reinstall-package quant \
    --link-mode copy --python /usr/bin/python3.14
[[ $(readlink -f "$target/bin/python") == /usr/bin/python3.14 ]]
# Console scripts produced by pip/uv embed the temporary build path.
find "$target/bin" -maxdepth 1 -type f -delete
cat > "$target/bin/quant" <<'EOF'
#!/bin/sh
exec /opt/quant/current/bin/python -I -B -m quant.cli "$@"
EOF
chmod 755 "$target/bin/quant"
"$target/bin/python" -I -B -c 'import quant.dashboard.hosted, quant.cli'
"$target/bin/python" -I -B -m quant.cli query --help | grep 'health' >/dev/null
diff -qr --exclude=__pycache__ src/quant "$target/lib/python3.14/site-packages/quant"
revision=$(git rev-parse --short=12 HEAD)
if [[ -n $(git status --porcelain --untracked-files=no) ]]; then revision+=-dirty; fi
echo "$revision" > "$target/lib/python3.14/site-packages/quant/REVISION"

# Serve pinned chart dependencies locally under the dashboard's CSP.
static="$target/lib/python3.14/site-packages/quant/dashboard/static"
asset() {
    local url="https://cdn.jsdelivr.net/npm/$1" file="${1##*/}"
    curl -fsSL --max-time 45 --proto '=https' "$url" -o "$static/$file"
    echo "$2  $static/$file" | sha256sum --check
    sed -i "s|$url|/$file|" "$static/index.html"
}
asset chart.js@4.4.4/dist/chart.umd.min.js b38076762f7363bc9e912b68b8e034826798db5df26bb61f000ec2e7a3137bc7
asset chartjs-adapter-date-fns@3.0.0/dist/chartjs-adapter-date-fns.bundle.min.js ea7ab30d26c38dcf1f2d26bb43e73a94537b58f1906f55e1a546dd09321b5615
if grep -q 'https://' "$static/index.html"; then exit 1; fi

# A dependency-free copy of the same query client for other machines.
client=$(mktemp -d)
trap 'rm -rf -- "$client"' EXIT
mkdir "$client/quant"
cp src/quant/{__init__,api_client,query_cli}.py "$client/quant/"
cat > "$client/__main__.py" <<'PY'
import sys
from quant.query_cli import main
if sys.argv[1:2] == ["status"]:
    main(sys.argv[1:], human_status=True)
elif sys.argv[1:2] == ["query"]:
    main(sys.argv[2:])
else:
    sys.exit("Usage: quant status [--json] | quant query --help")
PY
python3 -m zipapp "$client" -p '/usr/bin/env python3' -o "$target/bin/quant-client"
