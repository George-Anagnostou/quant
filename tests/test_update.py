import io
import json
import subprocess
from contextlib import chdir, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from quant import _activate, deploy, update
from quant.cli import main


class UpdateTests(TestCase):
    """Use a real local Git origin, with no network, sudo, or service access."""

    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
             "-c", "commit.gpgsign=false", *args], cwd=cwd, text=True,
        ).strip()

    def commit(self, directory, message):
        (directory / "file").write_text(message)
        self.git("add", "file", cwd=directory)
        self.git("commit", "-qm", message, cwd=directory)
        return self.git("rev-parse", "HEAD", cwd=directory)

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.source = root / "fork"
        self.git("init", "-q", "-b", "main", self.source)
        self.before = self.commit(self.source, "initial")
        self.git("clone", "-q", self.source, root / "checkout")
        self.enterContext(chdir(root / "checkout"))
        self.after = self.commit(self.source, "release")
        self.release = root / "releases" / self.before[:12]
        self.release.mkdir(parents=True)
        current = root / "current"
        current.symlink_to(self.release)
        self.enterContext(patch.object(_activate, "ROOT", root))
        self.enterContext(patch.object(_activate, "CURRENT", current))
        self.enterContext(patch.object(update, "require_checkout"))
        self.enterContext(patch.object(update, "settings", return_value="https://quant.test"))
        self.verify = self.enterContext(patch.object(update, "verify"))
        self.exec = self.enterContext(patch("quant.update.os.execvpe"))
        self.prompt = self.enterContext(patch("builtins.input", return_value="no"))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def test_json_check_does_not_move_refs_or_touch_service(self):
        refs = self.git("show-ref")
        main(["update", "--check", "--json"])
        info = json.loads(self.output.getvalue())
        self.assertEqual(info["branch"], "main")
        self.assertEqual(info["target"], self.after)
        self.assertTrue(info["updateAvailable"])
        self.assertEqual(refs, self.git("show-ref"))
        self.assertEqual(Path("file").read_text(), "initial")
        self.prompt.assert_not_called()
        self.verify.assert_not_called()
        self.exec.assert_not_called()

    def test_cancel_and_retry(self):
        update.update()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.before)
        self.exec.assert_not_called()
        self.prompt.return_value = "y"
        update.update()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.after)
        self.assertNotIn("--yes", self.exec.call_args.args[1])
        # Deployment did not happen: the next attempt must still run the wizard.
        update.update(yes=True)
        self.assertEqual(self.exec.call_count, 2)
        _, args, env = self.exec.call_args.args
        self.assertEqual(args, ["uv", "run", "--isolated", "--locked", "quant", "deploy", "--yes"])
        self.assertEqual(env["QUANT_UPDATE_EXPECTED"], f"{self.release}:{self.after}")

    def test_current_verifies_without_install(self):
        self.git("reset", "--hard", self.before, cwd=self.source)
        update.update()
        self.verify.assert_called_once()
        self.exec.assert_not_called()
        self.prompt.assert_not_called()

    def test_wrong_branch_dirty_and_divergent_history(self):
        self.git("switch", "-qc", "topic")
        with self.assertRaisesRegex(RuntimeError, "default branch"):
            update.update(yes=True)
        self.git("switch", "-q", "main")
        Path("file").write_text("work")
        with self.assertRaisesRegex(RuntimeError, "local changes"):
            update.update(yes=True)
        local = self.commit(Path.cwd(), "local")
        with self.assertRaisesRegex(RuntimeError, "fast-forward"):
            update.update(yes=True)
        self.assertEqual(self.git("rev-parse", "HEAD"), local)
        self.exec.assert_not_called()

    def test_installed_release_cannot_be_downgraded(self):
        local = self.commit(Path.cwd(), "private")
        self.git("reset", "--hard", self.before)
        replacement = self.release.with_name(local[:12])
        replacement.mkdir()
        _activate.CURRENT.unlink()
        _activate.CURRENT.symlink_to(replacement)
        with self.assertRaisesRegex(RuntimeError, "fast-forward the installation"):
            update.update(yes=True)
        self.exec.assert_not_called()

    def test_handoff_refuses_changed_target(self):
        with patch.object(deploy, "require_checkout"), patch.dict(
            "os.environ", QUANT_UPDATE_EXPECTED=f"{self.release}:{self.after}"
        ), self.assertRaisesRegex(RuntimeError, "changed during update"):
            deploy.deploy(yes=True)

    def test_missing_install_and_invalid_flags(self):
        with self.assertRaisesRegex(ValueError, "--json requires"):
            update.update(structured=True)
        _activate.CURRENT.unlink()
        with self.assertRaisesRegex(RuntimeError, "deploy first"):
            update.update(yes=True)
        self.exec.assert_not_called()
