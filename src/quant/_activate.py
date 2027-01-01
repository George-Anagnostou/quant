"""Privileged phase of quant deploy. Run under isolated system Python, stdlib only."""

import fcntl
import getpass
import grp
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import warnings

ROOT = Path("/opt/quant")
CURRENT = ROOT / "current"
CONFIG = Path("/etc/quant")
STATE = Path("/var/lib/quant")
SYSTEM = Path("/etc/systemd/system")
UNITS = ("quant.service", "quant-backup.service", "quant-backup.timer")
KEYS = ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY")


def run(*args, capture=False):
    result = subprocess.run(
        args, check=True, text=True, stdout=subprocess.PIPE if capture else None
    )
    return result.stdout.strip() if capture else None


def credential(name, stage, interactive):
    for path in (CONFIG / name, stage / name):
        if path.is_file() and path.stat().st_size:
            value = path.read_text().strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
                raise RuntimeError(
                    f"Invalid {name}. Check the stored credential or environment."
                )
            return value
    if not interactive:
        raise RuntimeError(f"Missing {name}; export it or run the interactive wizard.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            value = getpass.getpass(f"Alpaca paper account {name} (hidden): ").strip()
            if re.fullmatch(r"[A-Za-z0-9_-]+", value):
                return value
            print("A non-empty Alpaca credential is required.")


def validate_host(fresh, target, previous):
    tools = ["install", "chmod", "systemctl", "systemd-run"]
    if fresh:
        tools.append("useradd")
    for tool in tools:
        if not shutil.which(tool):
            raise RuntimeError(f"Missing system command: {tool}")
    if fresh:
        for path in (
            ROOT,
            CONFIG,
            STATE,
            Path("/var/lib/quant-backup"),
            *(SYSTEM / name for name in UNITS),
        ):
            if os.path.lexists(path):
                raise RuntimeError(f"Already exists: {path}")
        for lookup in (pwd.getpwnam, grp.getgrnam):
            try:
                lookup("quant")
            except KeyError:
                continue
            raise RuntimeError("A quant user or group already exists.")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 8001))
    else:
        if (
            not CURRENT.is_symlink()
            or CURRENT.resolve(strict=True) != previous
            or previous.parent != ROOT / "releases"
            or os.path.lexists(target)
        ):
            raise RuntimeError(
                "Unexpected release layout. Inspect /opt/quant before retrying."
            )
        for path in (
            STATE / "quant.db",
            CONFIG / "server.env",
            CONFIG / "api-token",
            CONFIG / "web-password",
        ):
            if not path.is_file() or not path.stat().st_size:
                raise RuntimeError(f"Missing required file: {path}")
        run("systemctl", "is-active", "--quiet", "quant.service")
        run("systemctl", "is-enabled", "--quiet", "quant-backup.timer")
        if (
            run(
                "systemctl",
                "show",
                "-p",
                "User",
                "--value",
                "quant.service",
                capture=True,
            )
            != "quant"
        ):
            raise RuntimeError("Unexpected service account.")


def probe(candidate, credentials, fresh):
    run(
        "systemd-run",
        "--quiet",
        "--wait",
        "--pipe",
        "--collect",
        "-p",
        "DynamicUser=yes" if fresh else "User=quant",
        "-p",
        "ProtectHome=yes",
        "-p",
        "ProtectSystem=strict",
        "-p",
        "NoNewPrivileges=yes",
        *(
            opt
            for key in KEYS
            for opt in ("-p", f"LoadCredential={key}:{credentials / key}")
        ),
        candidate / "bin/python",
        "-I",
        "-B",
        "-m",
        "quant.alpaca",
    )


def activate(stage, revision, previous, interactive):
    fresh = previous is None
    target = ROOT / "releases" / revision
    validate_host(fresh, target, previous)
    with (
        TemporaryDirectory(dir="/run", prefix="quant-keys-") as private,
        TemporaryDirectory(dir="/opt", prefix=".quant-stage-") as folder,
    ):
        credentials = Path(private)
        for key in KEYS:
            (credentials / key).write_text(credential(key, stage, interactive) + "\n")
        candidate = Path(folder) / "runtime"
        shutil.copytree(stage / "runtime", candidate, symlinks=True)
        # Make the release traversable without following interpreter symlinks.
        run("chmod", "-R", "u=rwX,go=rX", candidate)
        Path(folder).chmod(0o755)
        try:
            probe(candidate, credentials, fresh)
        except subprocess.CalledProcessError as error:
            raise RuntimeError(
                "Alpaca verification failed. Check credentials, network and SIP "
                "access. No service changes were made."
            ) from error
        print("Alpaca verified. Activating the release…", flush=True)
        try:
            if fresh:
                CONFIG.mkdir(mode=0o700)
                for name in ("server.env", "api-token", "web-password"):
                    run("install", "-m", "0600", stage / name, CONFIG / name)
                run(
                    "useradd",
                    "--system",
                    "--user-group",
                    "--home-dir",
                    STATE,
                    "--shell",
                    "/usr/sbin/nologin",
                    "quant",
                )
                run("install", "-d", "-m", "0755", ROOT, ROOT / "releases")
                run("install", "-d", "-o", "quant", "-g", "quant", "-m", "0700", STATE)
                run(
                    "install",
                    "-o",
                    "quant",
                    "-g",
                    "quant",
                    "-m",
                    "0600",
                    stage / "quant.db",
                    STATE / "quant.db",
                )
            else:
                run("systemctl", "stop", "quant-backup.timer")
                run("systemctl", "disable", "--now", "quant.service")
                run("systemctl", "start", "quant-backup.service")
                if (
                    run(
                        "systemctl",
                        "show",
                        "-p",
                        "Result",
                        "--value",
                        "quant-backup.service",
                        capture=True,
                    )
                    != "success"
                ):
                    raise RuntimeError("Pre-upgrade backup failed.")
            for key in KEYS:
                run("install", "-m", "0600", credentials / key, CONFIG / key)
            candidate.rename(target)
            link = ROOT / f".next-{revision}"
            link.symlink_to(Path("releases") / revision)
            link.replace(CURRENT)
            for name in UNITS:
                run("install", "-m", "0644", stage / "deploy" / name, SYSTEM / name)
            run("systemctl", "daemon-reload")
            run("systemctl", "enable", "--now", "quant.service", "quant-backup.timer")
            if fresh:
                run("systemctl", "start", "quant-backup.service")
        except BaseException:
            print(
                "Activation interrupted. Check systemctl status quant.service quant-backup.timer. "
                "No automatic rollback was attempted.",
                file=sys.stderr,
            )
            raise


def main():
    if os.geteuid() != 0 or len(sys.argv) != 5:
        raise RuntimeError("Use quant deploy as a regular user.")
    stage, revision, previous, mode = sys.argv[1:]
    if (
        not re.fullmatch("[a-f0-9]{12}", revision)
        or (previous != "-" and not Path(previous).is_absolute())
        or mode not in {"batch", "interactive"}
        or not Path(stage).is_absolute()
    ):
        raise RuntimeError("Invalid deployment parameters.")
    os.environ.clear()
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.umask(0o077)
    os.chdir("/")
    with open("/run/quant-deploy.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        activate(Path(stage), revision, None if previous == "-" else Path(previous), mode == "interactive")


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
        getpass.GetPassWarning,
        EOFError,
    ) as error:
        sys.exit(f"Quant installation failed: {error}")
