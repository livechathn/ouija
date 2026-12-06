"""`ouija connect` tests. They use fake agent CLIs on a temporary PATH and a temporary HOME; the real claude, codex,
opencode and gemini are never run and no real client config is touched."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ouija import config, connect  # noqa: E402

FAKE = """#!/bin/sh
c=$(basename "$0"); d="$FAKE_STATE"
echo "$c $*" >> "$d/calls.log"
case "$c $1 $2" in
  "claude mcp get"|"codex mcp get") [ -f "$d/$c.reg" ] && { cat "$d/$c.reg"; exit 0; }; echo "not found" >&2; exit 1 ;;
  "claude mcp add"|"codex mcp add"|"opencode mcp add"|"gemini mcp add") echo "$*" > "$d/$c.reg"; exit 0 ;;
  "claude mcp remove"|"codex mcp remove"|"gemini mcp remove") rm -f "$d/$c.reg"; exit 0 ;;
  "opencode mcp list"|"gemini mcp list") [ -f "$d/$c.reg" ] && echo "ouija  connected"; echo "other-server  connected"; exit 0 ;;
esac
exit 3
"""


class ConnectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ouija-connect-")
        self.home = Path(self.tmp, "home")
        self.home.mkdir()
        self.bin = Path(self.tmp, "fakebin")
        self.bin.mkdir()
        self.state = Path(self.tmp, "fakestate")
        self.state.mkdir()
        for name in ("claude", "codex", "opencode", "gemini"):
            (self.bin / name).write_text(FAKE)
            (self.bin / name).chmod(0o755)
        self.conf = Path(self.tmp, "agents.json")
        shutil.copyfile(str(ROOT / "examples" / "agents.json"), str(self.conf))
        self.orig = self.conf.read_text()
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
                    "OUIJA_CONFIG": str(self.conf), "OUIJA_STATE": str(Path(self.tmp, "st")), "FAKE_STATE": str(self.state)}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def connect(self, *args, stdin=""):
        return subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), "connect", *args], capture_output=True,
                              text=True, env=self.env, input=stdin, timeout=60)

    def calls(self):
        p = self.state / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    def agents(self):
        return {a["id"]: a for a in json.loads(self.conf.read_text())["agents"]}

    exe = str(ROOT / "bin" / "ouija")      # no `ouija` on the fake PATH: the checkout's own entry point is used

    def test_claude_registers_without_identity_and_sets_command(self):
        r = self.connect("--client", "claude", "--agent", "agent-a", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"claude mcp add -s user ouija -- {self.exe} mcp", self.calls())
        self.assertFalse(any("OUIJA_ME" in c for c in self.calls()))
        cmd = self.agents()["agent-a"]["command"]
        self.assertEqual(cmd, shlex_quote(str(self.bin / "claude")))
        before = json.loads(self.orig)["agents"]
        after = json.loads(self.conf.read_text())["agents"]
        self.assertEqual(before[1:], after[1:])                     # other agents untouched
        self.assertEqual(Path(str(self.conf) + ".bak").read_text(), self.orig)
        self.assertIn("ALREADY RUNNING must be restarted", r.stdout)
        self.assertIn("does not inherit the old conversation", r.stdout)
        self.assertFalse(Path(str(self.conf) + ".tmp").exists())

    def test_as_pins_identity_for_codex(self):
        r = self.connect("--client", "codex", "--as", "agent-b", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"codex mcp add ouija --env OUIJA_ME=agent-b -- {self.exe} mcp", self.calls())
        self.assertIn("codex", self.agents()["agent-b"]["command"])

    def test_idempotent_replace(self):
        self.connect("--client", "claude", "--agent", "agent-a", "--yes")
        first = self.conf.read_text()
        r = self.connect("--client", "claude", "--agent", "agent-a", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("already registered", r.stdout)
        log = self.calls()
        self.assertIn("claude mcp remove ouija", log)
        self.assertEqual(len([c for c in log if c.startswith("claude mcp add")]), 2)
        self.assertEqual(self.conf.read_text(), first)               # config unchanged on re-run
        self.assertEqual(len((self.state / "claude.reg").read_text().splitlines()), 1)

    def test_keep_existing(self):
        self.connect("--client", "claude", "--agent", "agent-a", "--yes")
        n = len(self.calls())
        r = self.connect("--client", "claude", "--agent", "agent-a", stdin="n\nkeep\n")   # no pin, keep
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("kept the existing registration", r.stdout)
        self.assertEqual([c for c in self.calls()[n:] if " add " in c or " remove " in c], [])

    def test_interactive_pin_explains_tradeoff(self):
        r = self.connect("--client", "claude", "--agent", "agent-c", stdin="y\n")
        self.assertIn("ONE registration serves every window", r.stdout)
        self.assertIn("claude mcp add -s user ouija -e OUIJA_ME=agent-c -- ", "\n".join(self.calls()))

    def test_real_custom_command_not_overwritten_with_yes(self):
        data = json.loads(self.orig)
        data["agents"][0]["command"] = "my-own-cli --flag"
        self.conf.write_text(json.dumps(data))
        self.connect("--client", "claude", "--agent", "agent-a", "--yes")
        self.assertEqual(self.agents()["agent-a"]["command"], "my-own-cli --flag")

    def test_opencode_and_replace_limit(self):
        r = self.connect("--client", "opencode", "--agent", "agent-b", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"opencode mcp add --global ouija -- {self.exe} mcp", self.calls())
        r = self.connect("--client", "opencode", "--agent", "agent-b", "--yes")      # already there, no remove command
        self.assertEqual(r.returncode, 1)
        self.assertIn("no command to remove", r.stdout)

    def test_gemini_command_and_snippet_with_identity(self):
        self.connect("--client", "gemini", "--agent", "agent-c", "--yes")
        self.assertIn(f"gemini mcp add -s user ouija {self.exe} mcp", self.calls())
        n = len(self.calls())
        shutil.rmtree(self.state)
        self.state.mkdir()
        r = self.connect("--client", "gemini", "--as", "agent-c", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('"OUIJA_ME": "agent-c"', r.stdout)
        self.assertFalse(any(" add " in c for c in self.calls()))

    def test_dry_run_changes_nothing(self):
        r = self.connect("--client", "claude", "--agent", "agent-a", "--yes", "--dry-run")
        self.assertIn("dry run", r.stdout)
        self.assertEqual(self.conf.read_text(), self.orig)
        self.assertFalse(any(" add " in c for c in self.calls()))

    def test_bad_input(self):
        self.assertEqual(self.connect("--client", "claude", "--as", "nobody", "--yes").returncode, 2)
        self.assertEqual(self.connect("--client", "notaclient").returncode, 2)
        self.env["PATH"] = "/usr/bin:/bin"
        r = self.connect("--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no agent CLI found", r.stderr)
        r = self.connect("--client", "claude", "--yes")                              # CLI missing: snippet, no crash
        self.assertEqual(r.returncode, 1)
        self.assertIn("claude mcp add", r.stdout)

    def test_creates_config_when_missing(self):
        self.conf.unlink()
        r = self.connect("--client", "claude", "--agent", "agent-a", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("created", r.stdout)
        self.assertIn("claude", self.agents()["agent-a"]["command"])

    def test_update_agent_command_unit(self):
        connect.update_agent_command(self.conf, "agent-c", "tool --x")
        self.assertEqual(self.agents()["agent-c"]["command"], "tool --x")
        self.assertEqual(Path(str(self.conf) + ".bak").read_text(), self.orig)
        with self.assertRaises(config.ConfigError):
            connect.update_agent_command(self.conf, "ghost", "x")
        self.assertEqual(self.agents()["agent-c"]["command"], "tool --x")


def shlex_quote(s):
    import shlex
    return shlex.quote(s)


if __name__ == "__main__":
    unittest.main()
