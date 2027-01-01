"""Resolve the operator's Git update channel and hand off to the selected wizard."""

import json
import os
import re
from pathlib import Path

from quant import _activate
from quant.deploy import require_checkout, run, settings, verify


def git(*args):
    return run("git", *args, capture=True, GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")


def checkout(branch):
    if git("branch", "--show-current") != branch:
        raise RuntimeError(f"Switch to the default branch ({branch}) of your trusted origin.")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise RuntimeError("Commit or set aside local changes before updating.")
    return git("rev-parse", "HEAD")


def update(*, check=False, yes=False, structured=False):
    if structured and not check:
        raise ValueError("--json requires --check")
    require_checkout()
    if not _activate.CURRENT.is_symlink():
        raise RuntimeError("No system installation found. Use quant deploy first.")
    previous = _activate.CURRENT.resolve(strict=True)
    installed = previous.name
    if previous.parent != _activate.ROOT / "releases" or not re.fullmatch("[a-f0-9]{12}", installed):
        raise RuntimeError("Unexpected installation layout. Inspect /opt/quant/current.")
    remote = git("ls-remote", "--symref", "origin", "HEAD")
    match = re.fullmatch(r"ref: refs/heads/(\S+)\tHEAD\n([a-f0-9]{40}|[a-f0-9]{64})\tHEAD", remote)
    if not match:
        raise RuntimeError("Cannot determine origin's default branch.")
    branch, target = match.groups()
    head = checkout(branch)
    if not target.startswith(installed) or head != target:
        # A check leaves tracking refs untouched. Applying refreshes origin's
        # tracking branch so a fast-forward does not appear as local work.
        ref = f"refs/heads/{branch}"
        if not check:
            ref += f":refs/remotes/origin/{branch}"
        git("fetch", "--no-write-fetch-head", "--no-tags", "--no-recurse-submodules",
            "--refmap=", "origin", ref)
    commits = git("rev-parse", f"--disambiguate={installed}").splitlines()
    if len(commits) != 1:
        raise RuntimeError("Installed revision missing or ambiguous. Use a full clone of the installation source.")
    for label, commit in (("checkout", head), ("installation", commits[0])):
        try:
            git("merge-base", "--is-ancestor", commit, target)
        except RuntimeError as error:
            raise RuntimeError(f"Cannot fast-forward the {label}. Check origin and Git history.") from error
    available = commits[0] != target
    if structured:
        print(json.dumps(dict(branch=branch, installed=installed, checkout=head,
                              target=target, updateAvailable=available, checkoutBehind=head != target)))
        return
    print(f"Installed: {installed} · checkout: {head[:12]} · origin/{branch}: {target[:12]}")
    print("Update available." if available else "Installed release is current.")
    if check:
        return
    config = Path.home() / ".config/quant"
    origin = settings(config)
    if available or head != target:
        if head != target:
            print(f"Fast-forward {branch} to {target[:12]}.")
        if available:
            print(f"Deploy to {origin} using the selected revision's wizard. Brief service interruption.")
        if not yes and input("Proceed? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Cancelled. Checkout and service unchanged.")
            return
        if checkout(branch) != head or _activate.CURRENT.resolve() != previous:
            raise RuntimeError("Checkout or installation changed. Run quant update again.")
        if head != target:
            git("merge", "--ff-only", "--no-overwrite-ignore", target)
        if checkout(branch) != target:
            raise RuntimeError("Checkout does not match the selected update. Deployment stopped.")
    if not available:
        verify(config, origin, installed, False)
        return
    # Start a new interpreter with the target lockfile and deployment code.
    command = ["uv", "run", "--isolated", "--locked", "quant", "deploy"]
    if yes:
        command.append("--yes")
    print("Starting the updated deployment wizard…", flush=True)
    os.execvpe("uv", command, {**os.environ, "QUANT_UPDATE_EXPECTED": f"{previous}:{target}"})
