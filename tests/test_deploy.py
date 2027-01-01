import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from quant import _activate, deploy
from quant.cli import main


class WizardTests(TestCase):
    def test_cli_dispatch(self):
        with patch.object(deploy, "deploy") as wizard:
            main(["deploy", "--check"])
            wizard.assert_called_once_with(check=True, origin=None, yes=False)
            main(["deploy", "--yes", "--origin", "https://quant.test"])
            wizard.assert_called_with(
                check=False, origin="https://quant.test", yes=True
            )

    def test_origin_rejects_unsafe_inputs_and_reprompts(self):
        self.assertEqual(deploy.validate_origin("https://Quant.TEST:443/"), "https://quant.test")
        for url in (
            "http://quant.test",
            "https://user@host",
            "https://test/path",
            "https://test:0",
            "https://test:90000",
            "https://test\nOTHER=1",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                deploy.validate_origin(url)
        with patch(
            "builtins.input", side_effect=["invalid", "https://quant.test:4433/"]
        ):
            self.assertEqual(deploy.ask_origin(), "https://quant.test:4433")

    def test_generated_operator_settings(self):
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            deploy.generate(stage, "https://quant.test")
            for file in stage.iterdir():
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(deploy.settings(stage), "https://quant.test")
            self.assertNotEqual(
                (stage / "api-token").read_text(), (stage / "web-password").read_text()
            )
            (stage / "remote.json").chmod(0o644)
            with self.assertRaisesRegex(ValueError, "0600"):
                deploy.settings(stage)

    def test_verification_requires_both_units(self):
        def run(*args, **kwargs):
            if args == ("systemctl", "is-active", "quant-backup.timer"):
                raise RuntimeError("inactive timer")
            if args[0] == "systemctl":
                self.assertEqual(args, ("systemctl", "is-active", "quant.service"))

        with patch.object(deploy, "run", side_effect=run), self.assertRaisesRegex(RuntimeError, "quant-backup.timer"):
            deploy.verify(Path("config"), "https://quant.test", "new", False)

    def test_verification_rejects_stale_local_or_remote_server(self):
        for stale in ("client.json", "remote.json"):
            def run(*args, **kwargs):
                if args[-1] == "status":
                    revision = "old" if kwargs["QUANT_CLIENT_CONFIG"].endswith(stale) else "new"
                    return json.dumps({"data": {"revision": revision, "status": "ok"}})
            with self.subTest(stale=stale), patch.object(deploy, "run", side_effect=run), \
                    patch.object(deploy, "render_status", return_value="ok"), \
                    self.assertRaisesRegex(RuntimeError, "did not reach"):
                deploy.verify(Path("config"), "https://quant.test", "new", False)

    def test_upgrade_refuses_changed_release_under_lock(self):
        with TemporaryDirectory() as tmp, patch.object(_activate, "ROOT", Path(tmp)), \
                patch.object(_activate, "CURRENT", Path(tmp) / "current"), \
                patch.object(_activate.shutil, "which", return_value="/bin/tool"):
            releases = Path(tmp) / "releases"
            (releases / "other").mkdir(parents=True)
            _activate.CURRENT.symlink_to(releases / "other")
            with self.assertRaisesRegex(RuntimeError, "layout"):
                _activate.validate_host(False, releases / "new", releases / "old")

    def test_install_then_rerun_reuses_existing_release(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            root = home / "opt"
            revision = "123456789abc"
            current = root / "current"
            for name, path in (
                ("ROOT", root),
                ("CURRENT", current),
                ("CONFIG", home / "etc"),
                ("STATE", home / "state"),
            ):
                self.enterContext(patch.object(_activate, name, path))
            self.enterContext(patch.object(Path, "home", return_value=home))
            self.enterContext(patch.object(Path, "is_dir", return_value=True))
            self.enterContext(patch("quant.deploy.os.geteuid", return_value=1000))
            self.enterContext(
                patch("quant.deploy.shutil.which", return_value="/bin/tool")
            )
            self.enterContext(patch("quant.deploy.sys.platform", "linux"))
            self.enterContext(patch("quant.deploy.PYTHON", Path(__file__)))
            self.enterContext(patch("quant.deploy.build"))
            self.enterContext(patch("quant.deploy.preflight"))
            self.enterContext(
                patch("builtins.input", side_effect=AssertionError("prompt"))
            )
            verify = self.enterContext(patch("quant.deploy.verify"))

            def command(*args, **kwargs):
                if args[0] == "git":
                    return revision if args[1] == "rev-parse" else ""
                self.assertEqual(args[:2], ("sudo", "-n"))
                self.assertEqual(args[-2:], ("-", "batch"))
                stage = args[-4]
                self.assertEqual(args[-5], stage / "_activate.py")
                for name in _activate.UNITS:
                    self.assertEqual((stage / "deploy" / name).read_bytes(), (Path("deploy") / name).read_bytes())
                root.mkdir()
                (root / revision).mkdir()
                current.symlink_to(root / revision)

            with patch.object(deploy, "run", side_effect=command) as run:
                deploy.deploy(origin="https://quant.test", yes=True)
                deploy.deploy(yes=True)
            self.assertEqual(sum(c.args[0] == "sudo" for c in run.call_args_list), 1)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(
                deploy.settings(home / ".config/quant"), "https://quant.test"
            )
            self.assertTrue((home / ".local/bin/quant").is_symlink())

    def test_no_provider_secrets_in_build_environment(self):
        with (
            patch.dict(os.environ, dict.fromkeys(_activate.KEYS, "private")),
            patch("quant.deploy.subprocess.run") as command,
        ):
            command.return_value.returncode = 0
            deploy.run("uv", "sync")
            for name in _activate.KEYS:
                self.assertNotIn(name, command.call_args.kwargs["env"])

    @patch("quant.deploy.run")
    def test_tailscale_rechecks_for_conflicts_before_publication(self, run):
        node = json.dumps(
            {"BackendState": "Running", "Self": {"DNSName": "host.test.ts.net."}}
        )
        for malformed in (["null"], ['{"Self":null}'], [node, '{"TCP":null}']):
            run.side_effect = malformed
            with self.assertRaises(RuntimeError):
                deploy.publish("https://host.test.ts.net:8444")
        for existing in (
            {"TCP": {"8444": {}}},
            {"Web": {"host.test.ts.net:8444": {}}},
            {"AllowFunnel": {"host.test.ts.net:8444": True}},
        ):
            run.reset_mock()
            run.side_effect = [node, json.dumps(existing)]
            with self.assertRaisesRegex(RuntimeError, "conflicting"):
                deploy.publish("https://host.test.ts.net:8444")
            self.assertEqual(run.call_count, 2)
        run.side_effect = [node, '{"TCP":{"443":{}}}', None]
        deploy.publish("https://host.test.ts.net:8444")
        run.assert_called_with(
            "sudo", "tailscale", "serve", "--bg", "--yes", "--https=8444", deploy.LOCAL
        )

    @patch("quant._activate.getpass.getpass")
    def test_only_prompt_for_missing_credentials(self, prompt):
        with (
            TemporaryDirectory() as tmp,
            patch.object(_activate, "CONFIG", Path(tmp) / "etc"),
        ):
            stage = Path(tmp)
            _activate.CONFIG.mkdir()
            name = _activate.KEYS[0]
            (stage / name).write_text("environment")
            (_activate.CONFIG / name).write_text("installed")
            self.assertEqual(_activate.credential(name, stage, True), "installed")
            (_activate.CONFIG / name).unlink()
            self.assertEqual(_activate.credential(name, stage, True), "environment")
            with self.assertRaisesRegex(RuntimeError, "Missing"):
                _activate.credential(_activate.KEYS[1], stage, False)
            prompt.assert_not_called()
            prompt.return_value = "supplied"
            self.assertEqual(
                _activate.credential(_activate.KEYS[1], stage, True), "supplied"
            )
            prompt.assert_called_once()


class ActivationTests(TestCase):
    """Exercise both activation paths without privileges, providers or systemd."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stage = self.root / "stage"
        (self.stage / "runtime").mkdir(parents=True)
        for name in _activate.KEYS:
            (self.stage / name).write_text("fake")
        self.revision = "123456789abc"
        self.calls = []
        self.start_patch = lambda *args, **kwargs: self.enterContext(
            patch(*args, **kwargs)
        )
        self.start_patch("quant._activate.ROOT", self.root / "quant")
        self.start_patch("quant._activate.CURRENT", _activate.ROOT / "current")
        self.start_patch("quant._activate.CONFIG", self.root / "etc")
        self.start_patch("quant._activate.STATE", self.root / "state")
        self.start_patch("quant._activate.SYSTEM", self.root / "system")
        self.start_patch(
            "quant._activate.TemporaryDirectory",
            side_effect=lambda **kw: TemporaryDirectory(dir=self.root),
        )
        self.start_patch("quant._activate.validate_host")
        self.start_patch("quant._activate.run", side_effect=self.command)

    def command(self, *args, **kwargs):
        self.calls.append(args)
        if args[:2] == ("install", "-d"):
            (_activate.ROOT / "releases").mkdir(parents=True, exist_ok=True)
        if args[:2] == ("systemctl", "show"):
            return "success"

    def test_failed_probe_leaves_running_service_alone(self):
        with (
            patch("quant._activate.probe", side_effect=RuntimeError("bad key")),
            self.assertRaisesRegex(RuntimeError, "bad key"),
        ):
            _activate.activate(self.stage, self.revision, Path("old"), False)
        self.assertEqual([cmd[0] for cmd in self.calls], ["chmod"])
        self.assertFalse(_activate.ROOT.exists())

    def test_fresh_install(self):
        _activate.activate(self.stage, self.revision, None, False)
        self.assertEqual(_activate.CURRENT.resolve().name, self.revision)
        self.assertTrue(any(cmd[0] == "useradd" for cmd in self.calls))
        self.assertIn("DynamicUser=yes", self.calls[1])
        self.assertNotIn("fake", str(self.calls))

    def test_upgrade_probes_before_stop_and_preserves_old_release(self):
        old = _activate.ROOT / "releases/old"
        old.mkdir(parents=True)
        _activate.CURRENT.symlink_to(old)
        _activate.activate(self.stage, self.revision, old, False)
        self.assertTrue(old.exists())
        self.assertEqual(_activate.CURRENT.resolve().name, self.revision)
        self.assertIn("User=quant", self.calls[1])
        self.assertEqual(self.calls[2], ("systemctl", "stop", "quant-backup.timer"))
        self.assertLess(
            self.calls.index(("systemctl", "start", "quant-backup.service")),
            self.calls.index(("systemctl", "daemon-reload")),
        )
        self.assertFalse(any(cmd[0] == "useradd" for cmd in self.calls))
