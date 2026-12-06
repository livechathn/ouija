"""Tests install.sh inside a temporary HOME. Nothing outside the temp directory is touched."""
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="ouija-home-")
        self.env = {"HOME": self.home, "PATH": os.environ["PATH"]}      # no XDG_* leaks
        self.dest = Path(self.home, ".local/share/ouija")
        self.link = Path(self.home, ".local/bin/ouija")
        self.conf = Path(self.home, ".config/ouija/agents.json")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def sh(self, *args, env=None):
        return subprocess.run(["sh", str(INSTALL), *args], capture_output=True, text=True, env=env or self.env, timeout=60)

    def test_install_from_dir_then_uninstall(self):
        r = self.sh("--from", str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.link.is_symlink())
        self.assertTrue(self.conf.is_file())
        self.assertIn("Next steps", r.stdout)
        # the installed command works and finds the example config
        d = subprocess.run([str(self.link), "doctor"], capture_output=True, text=True,
                           env=dict(self.env, OUIJA_STATE=self.home + "/st"), timeout=30)
        self.assertEqual(d.returncode, 0, d.stdout + d.stderr)
        self.assertIn("[ok] config", d.stdout)
        # an existing config is never overwritten, also on re-install
        self.conf.write_text('{"mine": true}')
        r = self.sh("--from", str(ROOT))
        self.assertEqual(self.conf.read_text(), '{"mine": true}')
        self.assertIn("config kept", r.stdout)
        # uninstall removes the program but keeps the config
        r = self.sh("--uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.link.exists() or self.link.is_symlink())
        self.assertFalse(self.dest.exists())
        self.assertTrue(self.conf.exists())

    def make_tarball(self):
        tgz = Path(self.home, "ouija.tar.gz")
        with tarfile.open(tgz, "w:gz") as t:
            for name in ("bin", "ouija", "examples"):
                t.add(ROOT / name, arcname=f"ouija-x/{name}", filter=lambda ti: None if "__pycache__" in ti.name else ti)
        return tgz

    def test_tarball_with_sha256(self):
        if not shutil.which("curl"):
            self.skipTest("curl not installed")
        tgz = self.make_tarball()
        good = hashlib.sha256(tgz.read_bytes()).hexdigest()
        env = dict(self.env, OUIJA_URL=f"file://{tgz}")
        bad = self.sh("--sha256", "0" * 64, env=env)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("mismatch", bad.stderr)
        self.assertFalse(self.dest.exists())                    # nothing installed on mismatch
        ok = self.sh("--sha256", good, env=env)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("SHA-256 verified", ok.stdout)
        self.assertTrue((self.dest / "bin/ouija").exists())

    def test_refuses_foreign_file_at_link(self):
        self.link.parent.mkdir(parents=True)
        self.link.write_text("not mine")
        r = self.sh("--from", str(ROOT))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.link.read_text(), "not mine")

    def test_reports_missing_dependency(self):
        # PATH with only the basics, no tmux: installer must warn but still install
        bindir = Path(self.home, "fakebin")
        bindir.mkdir()
        for tool in ("sh", "mktemp", "rm", "mkdir", "cp", "chmod", "ln", "dirname", "readlink", "uname", "cat", "cut", "tar"):
            p = shutil.which(tool)
            if p:
                os.symlink(p, bindir / tool)
        os.symlink(sys.executable, bindir / "python3")
        r = self.sh("--from", str(ROOT), env={"HOME": self.home, "PATH": str(bindir)})
        self.assertIn("missing: tmux", r.stderr.replace("missing:", "missing: ").replace("  ", " "))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("detected", r.stderr)

    def test_unknown_option(self):
        self.assertEqual(self.sh("--bogus").returncode, 2)


if __name__ == "__main__":
    unittest.main()
