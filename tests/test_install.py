"""Tests install.sh inside a temporary HOME. Nothing outside the temp directory is touched."""
import hashlib
import os
import re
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
        self.assertIn("ouija connect --auto", r.stdout)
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
        ok = subprocess.run(["sh", "-s", "--", "--sha256", good],
                            input=INSTALL.read_text(), capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("SHA-256 verified", ok.stdout)
        self.assertTrue((self.dest / "bin/ouija").exists())

    def test_adds_path_once_and_respects_zdotdir(self):
        zdotdir = Path(self.home, "zsh settings")
        bashrc = Path(self.home, ".bashrc")
        zshrc = zdotdir / ".zshrc"
        bashrc.write_text("# existing bash settings")
        env = dict(self.env, ZDOTDIR=str(zdotdir))
        for _ in range(2):
            result = self.sh("--from", str(ROOT), env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(Path(self.home, ".zshrc").exists())
        self.assertTrue(bashrc.read_text().startswith("# existing bash settings\n"))
        for shell, rc in (("bash", bashrc), ("zsh", zshrc)):
            self.assertEqual(rc.read_text().count("# ouija: local bin on PATH"), 1)
            if shutil.which(shell):
                result = subprocess.run([shell, "-c", '. "$1"; . "$1"; printf "%s" "$PATH"',
                                         shell, str(rc)], capture_output=True, text=True, env=env, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.split(os.pathsep).count(str(self.link.parent)), 1)

    def test_leaves_startup_files_alone_when_path_already_set(self):
        env = dict(self.env, PATH=f"{self.link.parent}{os.pathsep}{self.env['PATH']}")
        result = self.sh("--from", str(ROOT), env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for rc in (".zshrc", ".bashrc"):
            self.assertFalse(Path(self.home, rc).exists())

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
        for tool in ("sh", "mktemp", "rm", "mkdir", "cp", "chmod", "ln", "dirname", "readlink", "uname", "cat", "cut", "tar", "mv", "printf"):
            p = shutil.which(tool)
            if p:
                os.symlink(p, bindir / tool)
        os.symlink(sys.executable, bindir / "python3")
        r = self.sh("--from", str(ROOT), env={"HOME": self.home, "PATH": str(bindir)})
        self.assertIn("missing: tmux", r.stderr.replace("missing:", "missing: ").replace("  ", " "))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("detected", r.stderr)

    def tarball(self, version: str) -> Path:
        """A release-like tarball of this tree (with install.sh) whose __version__ is `version`."""
        stage = Path(self.home, "stage-" + version, "ouija-main")
        shutil.copytree(ROOT, stage, ignore=shutil.ignore_patterns("__pycache__", ".git", "tests"))
        init = stage / "ouija/__init__.py"
        init.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{version}"', init.read_text()))
        tgz = Path(self.home, f"ouija-{version}.tar.gz")
        with tarfile.open(tgz, "w:gz") as t:
            t.add(stage, arcname="ouija-main")
        return tgz

    def ouija(self, *args, url=None):
        env = dict(self.env, OUIJA_STATE=self.home + "/st")
        if url:
            env["OUIJA_URL"] = url
        return subprocess.run([str(self.link), *args], capture_output=True, text=True, env=env, timeout=120)

    def test_update_from_published_tarball(self):
        if not shutil.which("curl"):
            self.skipTest("curl not installed")
        v1, v2 = self.tarball("9.0.1"), self.tarball("9.0.2")
        r = self.sh(env=dict(self.env, OUIJA_URL=v1.as_uri()))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ouija update", r.stdout)
        self.assertIn("sha256=" + hashlib.sha256(v1.read_bytes()).hexdigest(), (self.dest / ".source").read_text())
        self.assertTrue((self.dest / "install.sh").is_file())
        # same tarball: nothing to do
        r = self.ouija("update", url=v1.as_uri())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("up to date", r.stdout)
        # a new one: --check only reports, a wrong --sha256 changes nothing
        r = self.ouija("update", "--check", url=v2.as_uri())
        self.assertIn("9.0.1 -> 9.0.2", r.stdout)
        r = self.ouija("update", "--sha256", "0" * 64, url=v2.as_uri())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("9.0.1", self.ouija("--version").stdout)
        # the real update, with the right hash; config is kept
        self.conf.write_text('{"mine": true}')
        r = self.ouija("update", "--sha256", hashlib.sha256(v2.read_bytes()).hexdigest(), url=v2.as_uri())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("9.0.1 -> 9.0.2", r.stdout)
        self.assertIn("9.0.2", self.ouija("--version").stdout)
        self.assertEqual(self.conf.read_text(), '{"mine": true}')
        self.assertFalse(Path(str(self.dest) + ".old").exists() or Path(str(self.dest) + ".new").exists())
        # an unreachable source changes nothing
        r = self.ouija("update", url=Path(self.home, "missing.tar.gz").as_uri())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("9.0.2", self.ouija("--version").stdout)

    def test_update_refuses_bad_tarball_and_checkouts(self):
        r = self.sh("--from", str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr)
        bad = Path(self.home, "bad.tar.gz")
        with tarfile.open(bad, "w:gz") as t:
            info = tarfile.TarInfo("ouija-main/../../escape.txt"); data = b"x"; info.size = 1
            import io; t.addfile(info, io.BytesIO(data))
        (self.dest / ".source").write_text("source=" + bad.as_uri() + "\nsha256=none\n")
        r = self.ouija("update")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(Path(self.home, "escape.txt").exists())
        # an install from the first release (no .source) can still update
        (self.dest / ".source").unlink()
        r = self.ouija("update", "--check", url=self.tarball("9.9.9").as_uri())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-> 9.9.9", r.stdout)
        # a checkout (no .source) is told to use git
        r = subprocess.run([sys.executable, str(ROOT / "bin/ouija"), "update"], capture_output=True, text=True,
                           env=dict(self.env), timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("git pull", r.stderr)

    def test_unknown_option(self):
        self.assertEqual(self.sh("--bogus").returncode, 2)


if __name__ == "__main__":
    unittest.main()
