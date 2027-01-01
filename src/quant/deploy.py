"""Operator side of `quant deploy`. Build and check everything without sudo."""

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit
import zipapp

from quant import _activate
from quant.query_cli import load_client_config, render_status

PYTHON = Path("/usr/bin/python3.14")
LOCAL = "http://127.0.0.1:8001"
TAILSCALE_PORT = "8444"
ASSETS = {
    "chart.js@4.4.4/dist/chart.umd.min.js": "b38076762f7363bc9e912b68b8e034826798db5df26bb61f000ec2e7a3137bc7",
    "chartjs-adapter-date-fns@3.0.0/dist/chartjs-adapter-date-fns.bundle.min.js": "ea7ab30d26c38dcf1f2d26bb43e73a94537b58f1906f55e1a546dd09321b5615",
}


def run(*args, capture=False, **env):
    clean = {
        k: v
        for k, v in os.environ.items()
        if k not in _activate.KEYS
        and k
        not in {"QUANT_API_BASE_URL", "QUANT_CLIENT_CONFIG", "CREDENTIALS_DIRECTORY"}
    }
    result = subprocess.run(
        args,
        env={**clean, **env},
        text=True,
        stdout=subprocess.PIPE if capture else None,
    )
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed (exit {result.returncode}).")
    return result.stdout.strip() if capture else None


def validate_origin(value):
    origin = value.strip().rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]+)?", origin):
        raise ValueError("Use an HTTPS hostname with optional port and no path.")
    parsed = urlsplit(origin)
    if (
        parsed.port == 0
        or len(parsed.hostname) > 253
        or any(
            not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
            for label in parsed.hostname.split(".")
        )
    ):
        raise ValueError("Invalid HTTPS hostname or port.")
    port = "" if parsed.port in (None, 443) else f":{parsed.port}"
    return f"https://{parsed.hostname}{port}"


def ask_origin():
    while True:
        try:
            return validate_origin(
                input("Private HTTPS origin (e.g. https://quant.example.org): ")
            )
        except ValueError as error:
            print(error)


def tailscale_origin():
    """Offer only an unused private listener on a connected tailnet."""
    node = json.loads(run("tailscale", "status", "--json", capture=True))
    if not isinstance(node, dict) or not isinstance(node.get("Self"), dict):
        raise RuntimeError("Cannot determine Tailscale identity.")
    hostname = node["Self"].get("DNSName") or ""
    hostname = hostname.rstrip(".") if isinstance(hostname, str) else ""
    if node.get("BackendState") != "Running" or not hostname.endswith(".ts.net"):
        raise RuntimeError("Tailscale is not connected with a private DNS name.")
    routes = json.loads(run("tailscale", "serve", "status", "--json", capture=True))
    if not isinstance(routes, dict) or any(
        not isinstance(routes.get(field, {}), dict) for field in ("TCP", "Web", "AllowFunnel")
    ):
        raise RuntimeError("Cannot confirm Tailscale Serve configuration.")
    port = TAILSCALE_PORT
    if (
        port in routes.get("TCP", {})
        or routes.get("Foreground")
        or any(
            k.endswith(":" + port)
            for field in ("Web", "AllowFunnel")
            for k in routes.get(field, {})
        )
    ):
        raise RuntimeError(
            "Tailscale Serve has an existing listener or conflicting route."
        )
    return validate_origin(f"https://{hostname}:{port}")


def choose_origin():
    if shutil.which("tailscale"):
        try:
            suggested = tailscale_origin()
        except (OSError, ValueError, RuntimeError) as error:
            print(f"Automatic Tailscale setup unavailable: {error}")
        else:
            if input(
                f"Publish privately via Tailscale Serve at {suggested}? [y/N] "
            ).strip().lower() in {"y", "yes"}:
                return suggested, True
    return ask_origin(), False


def publish(origin):
    if tailscale_origin() != origin:
        raise RuntimeError("Tailscale hostname changed; leaving the proxy untouched.")
    run(
        "sudo",
        "tailscale",
        "serve",
        "--bg",
        "--yes",
        f"--https={TAILSCALE_PORT}",
        LOCAL,
    )
    print(f"Check that tailnet policy grants trusted devices TCP {TAILSCALE_PORT}.")


def settings(config):
    local = load_client_config(config / "client.json")
    remote = load_client_config(config / "remote.json")
    if local.base_url != LOCAL + "/api/alpha" or local.token != remote.token:
        raise RuntimeError("Check the existing local and remote client configuration.")
    return validate_origin(remote.base_url.removesuffix("/api/alpha"))


def generate(stage, origin):
    token = secrets.token_urlsafe(32)
    (stage / "api-token").write_text(token + "\n")
    (stage / "web-password").write_text(secrets.token_urlsafe(24) + "\n")
    (stage / "server.env").write_text(f"QUANT_ORIGIN={origin}\n")
    for name, url in (("client", LOCAL), ("remote", origin)):
        (stage / f"{name}.json").write_text(
            json.dumps({"url": url, "token": token}) + "\n"
        )
    for name in (
        "client.json",
        "remote.json",
        "api-token",
        "web-password",
        "server.env",
    ):
        (stage / name).chmod(0o600)


def build(stage, revision):
    runtime = stage / "runtime"
    run(
        "uv",
        "sync",
        "--quiet",
        "--locked",
        "--no-editable",
        "--reinstall-package",
        "quant",
        "--link-mode",
        "copy",
        "--python",
        PYTHON,
        UV_PROJECT_ENVIRONMENT=str(runtime),
    )
    bin_dir = runtime / "bin"
    python = bin_dir / "python"
    if python.resolve() != PYTHON:
        raise RuntimeError("The release must use system Python.")
    # uv's generated console scripts contain absolute paths to the temporary build.
    for path in bin_dir.iterdir():
        if path.is_file() and not path.is_symlink():
            path.unlink()
    command = bin_dir / "quant"
    command.write_text(
        '#!/bin/sh\nexec /opt/quant/current/bin/python -I -B -m quant.cli "$@"\n'
    )
    command.chmod(0o755)
    package = runtime / "lib/python3.14/site-packages/quant"
    run("diff", "-qr", "--exclude=__pycache__", "src/quant", package)
    (package / "REVISION").write_text(revision + "\n")
    static = package / "dashboard/static"
    index = static / "index.html"
    html = index.read_text()
    for asset, digest in ASSETS.items():
        url = "https://cdn.jsdelivr.net/npm/" + asset
        output = static / Path(asset).name
        run(
            "curl",
            "-q",
            "-fsSL",
            "--max-time",
            "45",
            "--proto",
            "=https",
            url,
            "-o",
            output,
        )
        if hashlib.sha256(output.read_bytes()).hexdigest() != digest or url not in html:
            raise RuntimeError(f"Chart dependency verification failed: {output.name}")
        html = html.replace(url, "/" + output.name)
    if "https://" in html:
        raise RuntimeError("Dashboard still references external assets.")
    index.write_text(html)
    client = stage / "client"
    (client / "quant").mkdir(parents=True)
    for name in ("__init__.py", "api_client.py", "query_cli.py"):
        shutil.copyfile(package / name, client / "quant" / name)
    (client / "__main__.py").write_text(
        "import sys\nfrom quant.query_cli import main\n"
        'if sys.argv[1:2] == ["status"]:\n    main(sys.argv[1:], human_status=True)\n'
        'elif sys.argv[1:2] == ["query"]:\n    main(sys.argv[2:])\n'
        'else:\n    sys.exit("Usage: quant status [--json] | quant query --help")\n'
    )
    zipapp.create_archive(
        client, bin_dir / "quant-client", interpreter="/usr/bin/env python3"
    )
    run(python, "-I", "-B", "-m", "quant.cli", "deploy", "--help", capture=True)
    run(bin_dir / "quant-client", "status", "--help", capture=True)


def preflight(stage, origin):
    units = []
    for name in _activate.UNITS:
        unit = stage / name
        unit.write_text(
            (stage / "deploy" / name).read_text()
            .replace("/opt/quant/current", str(stage / "runtime"))
        )
        units.append(unit)
    run("systemd-analyze", "verify", *units)
    run(
        stage / "runtime/bin/python",
        "-I",
        "-B",
        "-c",
        """
from pathlib import Path
import sys
from quant.dashboard.hosted import configuration
from quant.database import initialize_database
from quant.status import ServerStatus
configuration()
path = Path(sys.argv[1])
initialize_database(path)
ServerStatus(path).snapshot()
""",
        stage / "quant.db",
        CREDENTIALS_DIRECTORY=str(stage),
        QUANT_ORIGIN=origin,
        QUANT_LOCAL_HOST=urlsplit(LOCAL).netloc,
    )


def verify(config, origin, revision, fresh, tailscale=False):
    client = _activate.CURRENT / "bin/quant"
    for _ in range(30):
        try:
            run(
                client,
                "query",
                "ready",
                "--timeout",
                "2",
                capture=True,
                QUANT_CLIENT_CONFIG=str(config / "client.json"),
            )
            break
        except RuntimeError:
            time.sleep(1)
    else:
        raise RuntimeError(
            "Local readiness failed. Inspect journalctl -u quant.service."
        )
    for unit in ("quant.service", "quant-backup.timer"):
        try:
            run("systemctl", "is-active", unit, capture=True)
        except RuntimeError as error:
            raise RuntimeError(f"Check systemctl status {unit}.") from error

    def status(filename):
        response = json.loads(
            run(client, "query", "status", capture=True, QUANT_CLIENT_CONFIG=str(config / filename))
        )
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict) or data.get("revision") != revision:
            raise RuntimeError(f"{filename} did not reach Quant {revision}.")
        return data

    data = status("client.json")
    print(render_status(data))
    if data["status"] == "degraded":
        raise RuntimeError("Quant is degraded. Inspect journalctl -u quant.service.")
    print(
        f"Browser: {origin}/ · username quant · password file: {config / 'web-password'}"
    )
    if fresh and not tailscale:
        print(
            f"Point your private HTTPS proxy at {LOCAL}, preserving Host and Authorization."
        )
        print(
            'Then run: QUANT_CLIENT_CONFIG="$HOME/.config/quant/remote.json" ~/.local/bin/quant status'
        )
        return
    try:
        if tailscale:
            publish(origin)
        status("remote.json")
    except (RuntimeError, OSError, ValueError) as error:
        raise RuntimeError(
            f"Local service ready; check private HTTPS proxy: {error}"
        ) from None
    print("Private HTTPS readiness verified from this host.")


def require_checkout():
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError(
            "Run as a regular Linux user. The wizard invokes sudo when required."
        )
    if not PYTHON.is_file():
        raise RuntimeError("Install /usr/bin/python3.14 for system deployment.")
    for tool in ("git", "uv", "curl", "diff", "systemd-analyze"):
        if not shutil.which(tool):
            raise RuntimeError(f"Missing prerequisite: {tool}")
    if (
        not Path("src/quant/deploy.py").is_file()
        or not Path("deploy/quant.service").is_file()
    ):
        raise RuntimeError(
            "Run uv run --locked quant deploy from the root of your Quant checkout."
        )


def deploy(*, check=False, origin=None, yes=False):
    require_checkout()
    revision = run("git", "rev-parse", "--short=12", "HEAD", capture=True)
    if run("git", "status", "--porcelain", capture=True):
        if not check:
            raise RuntimeError("Commit or set aside local changes first.")
        revision += "-dirty"
    config = Path.home() / ".config/quant"
    cli = Path.home() / ".local/bin/quant"
    previous = _activate.CURRENT.resolve() if _activate.CURRENT.is_symlink() else None
    fresh = previous is None
    expected = os.environ.pop("QUANT_UPDATE_EXPECTED", None)
    if expected:
        head = run("git", "rev-parse", "HEAD", capture=True)
        if fresh or expected != f"{previous}:{head}":
            raise RuntimeError("Installation or checkout changed during update. Run quant update again.")
    tailscale = False
    if origin is not None:
        origin = validate_origin(origin)
    if check:
        origin = origin or "https://quant.example.org"
    else:
        if not Path("/run/systemd/system").is_dir() or not shutil.which("sudo"):
            raise RuntimeError(
                "Deployment requires sudo and a running systemd system manager."
            )
        if fresh:
            for path in (
                _activate.ROOT,
                _activate.CONFIG,
                _activate.STATE,
                config,
                cli,
            ):
                if os.path.lexists(path):
                    raise RuntimeError(
                        f"Refusing to overwrite {path}. Inspect the existing installation."
                    )
            if not origin and yes:
                raise RuntimeError("Supply --origin for an unattended installation.")
            if not origin:
                origin, tailscale = choose_origin()
        else:
            existing = settings(config)
            if origin and origin != existing:
                raise RuntimeError("Upgrades preserve the existing HTTPS origin.")
            origin = existing
            if previous.name == revision:
                print(f"Quant {revision} is already installed. Checking readiness.")
                verify(config, origin, revision, False)
                return
        action = "Install" if fresh else "Upgrade"
        print(f"{action} Quant {revision} at {origin} · systemd · {LOCAL}")
        if fresh:
            print(
                "Creates the quant account, generates login credentials and starts the service."
            )
        else:
            print(
                "Reuses existing credentials and data. Brief downtime during activation."
            )
        if not (yes or expected) and input("Proceed? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Cancelled. No changes made.")
            return

    with TemporaryDirectory(prefix="quant-deploy-") as folder:
        stage = Path(folder)
        (stage / "deploy").mkdir()
        for name in _activate.UNITS:
            shutil.copyfile(Path("deploy") / name, stage / "deploy" / name)
        helper = stage / "_activate.py"
        shutil.copyfile("src/quant/_activate.py", helper)
        generate(stage, origin)
        print(f"Building and validating Quant {revision}…", flush=True)
        build(stage, revision)
        preflight(stage, origin)
        if check:
            print(
                "Build, clients, service units and temporary database passed. No service changes."
            )
            return
        if (
            run("git", "status", "--porcelain", capture=True)
            or run("git", "rev-parse", "--short=12", "HEAD", capture=True) != revision
        ):
            raise RuntimeError(
                "Checkout changed during the build; retry from a clean checkout."
            )
        for key in _activate.KEYS:
            if os.getenv(key):
                (stage / key).touch(mode=0o600)
                (stage / key).write_text(os.environ[key])
        if fresh:
            config.parent.mkdir(parents=True, exist_ok=True)
            cli.parent.mkdir(parents=True, exist_ok=True)
        else:
            # Verify the existing operator token before any service interruption.
            run(
                stage / "runtime/bin/quant-client",
                "query",
                "health",
                capture=True,
                QUANT_CLIENT_CONFIG=str(config / "client.json"),
            )
        print(
            "Checking the system installation and Alpaca paper credentials…", flush=True
        )
        run(
            "sudo",
            *(["-n"] if yes else []),
            PYTHON,
            "-I",
            "-B",
            helper,
            stage,
            revision,
            str(previous) if previous else "-",
            "batch" if yes else "interactive",
        )
        if fresh:
            config.mkdir(mode=0o700)
            for name in ("client.json", "remote.json", "web-password"):
                shutil.copyfile(stage / name, config / name)
                (config / name).chmod(0o600)
            cli.symlink_to(_activate.CURRENT / "bin/quant")
        verify(config, origin, revision, fresh, tailscale)
