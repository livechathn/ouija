"""`ouija connect` tests. They use fake agent CLIs on a temporary PATH and a temporary HOME; the real claude, codex,
opencode and agy are never run and no real client config is touched."""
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
if [ "${FAIL_CLIENT:-}" = "$c" ] && [ "$2" = add ]; then exit 9; fi
case "$c $1 $2" in
  "claude mcp get"|"codex mcp get") [ -f "$d/$c.reg" ] && { cat "$d/$c.reg"; exit 0; }; echo "not found" >&2; exit 1 ;;
  "claude mcp add"|"codex mcp add"|"agy mcp add") echo "$*" > "$d/$c.reg"; exit 0 ;;
  "claude mcp remove"|"codex mcp remove"|"agy mcp remove") rm -f "$d/$c.reg"; exit 0 ;;
  "opencode --version ") echo 1.19.6; exit 0 ;;
  "agy mcp list") [ -f "$d/$c.reg" ] && echo "ouija  connected"; echo "other-server  connected"; exit 0 ;;
esac
exit 3
"""

OLD_STOCK = r'''{
  "session": "ouija",
  "human": "human",
  "human_window": "room",
  "agents": [
    {
      "id": "DAE1",
      "window": "DAE1",
      "aliases": ["a"],
      "cwd": "~",
      "command": "echo 'PLACEHOLDER: no agent CLI set for this window. Run: ouija connect'"
    },
    {
      "id": "DAE2",
      "window": "DAE2",
      "aliases": ["b"],
      "cwd": "~",
      "command": "echo 'PLACEHOLDER: no agent CLI set for this window. Run: ouija connect'"
    },
    {
      "id": "DAE3",
      "window": "DAE3",
      "aliases": ["c"],
      "cwd": "~",
      "command": "echo 'PLACEHOLDER: no agent CLI set for this window. Run: ouija connect'",
      "extra_enter": false
    },
    {
      "id": "DAE4",
      "window": "DAE4",
      "aliases": [],
      "command": ""
    }
  ]
}
'''


class ConnectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ouija-connect-")
        self.home = Path(self.tmp, "home")
        self.home.mkdir()
        self.bin = Path(self.tmp, "fakebin")
        self.bin.mkdir()
        self.state = Path(self.tmp, "fakestate")
        self.state.mkdir()
        for name in ("claude", "codex", "opencode", "agy"):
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
        return {a["id"].lower(): a for a in json.loads(self.conf.read_text())["agents"]}

    exe = str(ROOT / "bin" / "ouija")      # no `ouija` on the fake PATH: the checkout's own entry point is used

    def test_claude_registers_without_identity_and_sets_command(self):
        r = self.connect("--client", "claude", "--agent", "damon", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"claude mcp add -s user ouija -- {self.exe} mcp", self.calls())
        self.assertFalse(any("OUIJA_ME" in c for c in self.calls()))
        cmd = self.agents()["damon"]["command"]
        self.assertEqual(cmd, shlex_quote(str(self.bin / "claude")))
        before = json.loads(self.orig)["agents"]
        after = json.loads(self.conf.read_text())["agents"]
        self.assertEqual(before[1:], after[1:])                     # other agents untouched
        self.assertEqual(Path(str(self.conf) + ".bak").read_text(), self.orig)
        self.assertIn("ALREADY RUNNING must be restarted", r.stdout)
        self.assertIn("does not inherit the old conversation", r.stdout)
        self.assertFalse(Path(str(self.conf) + ".tmp").exists())

    def test_as_pins_identity_for_codex(self):
        r = self.connect("--client", "codex", "--as", "turing", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"codex mcp add ouija --env OUIJA_ME=turing -- {self.exe} mcp", self.calls())
        self.assertIn("codex", self.agents()["turing"]["command"])

    def test_idempotent_replace(self):
        self.connect("--client", "claude", "--agent", "damon", "--yes")
        first = self.conf.read_text()
        r = self.connect("--client", "claude", "--agent", "damon", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("already registered", r.stdout)
        log = self.calls()
        self.assertIn("claude mcp remove ouija", log)
        self.assertEqual(len([c for c in log if c.startswith("claude mcp add")]), 2)
        self.assertEqual(self.conf.read_text(), first)               # config unchanged on re-run
        self.assertEqual(len((self.state / "claude.reg").read_text().splitlines()), 1)

    def test_keep_existing(self):
        self.connect("--client", "claude", "--agent", "damon", "--yes")
        n = len(self.calls())
        r = self.connect("--client", "claude", "--agent", "damon", stdin="keep\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("kept the existing registration", r.stdout)
        self.assertEqual([c for c in self.calls()[n:] if " add " in c or " remove " in c], [])

    def test_interactive_setup_does_not_prompt_for_identity(self):
        result = self.connect("--client", "claude", "--agent", "damon")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Pin OUIJA_ME", result.stdout)
        self.assertFalse(any("OUIJA_ME" in call for call in self.calls()))

    def test_real_custom_command_not_overwritten_with_yes(self):
        data = json.loads(self.orig)
        data["agents"][0]["command"] = "my-own-cli --flag"
        self.conf.write_text(json.dumps(data))
        self.connect("--client", "claude", "--agent", "damon", "--yes")
        self.assertEqual(self.agents()["damon"]["command"], "my-own-cli --flag")

    def test_opencode_direct_config_preserves_other_settings_and_removes_symmetrically(self):
        path = self.home / ".config/opencode/opencode.json"
        path.parent.mkdir(parents=True)
        original = {"theme": "dark", "mcp": {"another": {"type": "local", "command": ["example"]}}}
        raw = json.dumps(original)
        path.write_text(raw)
        opencode = self.home / ".opencode/bin/opencode"
        opencode.parent.mkdir(parents=True)
        (self.bin / "opencode").rename(opencode)
        args = ("--client", "opencode", "--as", "turing", "--yes")
        result = self.connect(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("1.19.6", result.stdout)
        self.assertEqual(json.loads(path.read_text()), {**original, "mcp": {**original["mcp"], "ouija": {
            "type": "local", "enabled": True, "command": [self.exe, "mcp"], "environment": {"OUIJA_ME": "turing"},
        }}})
        self.assertEqual(self.agents()["turing"]["command"], str(opencode))
        backup = path.with_name("opencode.json.ouija.bak")
        self.assertEqual(backup.read_text(), raw)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

        saved = path.stat().st_mtime_ns
        self.assertEqual(self.connect(*args).returncode, 0)
        self.assertEqual(path.stat().st_mtime_ns, saved)
        result = self.connect("--client", "opencode", "--remove")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(path.read_text()), original)
        self.assertEqual(self.calls(), ["opencode --version"] * 3)

    def test_auto_keeps_an_existing_opencode_pin(self):
        self.assertEqual(self.connect().returncode, 0)
        self.assertEqual(self.connect("--client", "opencode", "--as", "feynman", "--yes").returncode, 0)
        path = self.home / ".config/opencode/opencode.json"
        pinned = path.read_bytes()
        self.assertEqual(self.connect().returncode, 0)
        self.assertEqual(path.read_bytes(), pinned)

    def test_agy_detects_registers_verifies_and_replaces(self):
        self.env["PATH"] = f"{self.bin}:/usr/bin:/bin"
        for client in ("claude", "codex", "opencode"):
            (self.bin / client).unlink()
        result = self.connect("--agent", "damon", "--yes")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("agent CLIs found on PATH: agy", result.stdout)
        self.assertEqual(self.agents()["damon"]["command"], shlex_quote(str(self.bin / "agy")))

        result = self.connect("--client", "agy", "--as", "damon", "--yes")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [
            "agy mcp list",
            f"agy mcp add ouija {self.exe} mcp",
            "agy mcp list",
            "agy mcp list",
            "agy mcp remove ouija",
            f"agy mcp add --env OUIJA_ME=damon ouija {self.exe} mcp",
            "agy mcp list",
        ])

    def test_agy_inserts_separator_for_dash_prefixed_command(self):
        self.assertEqual(connect.add_argv("agy", "-launcher", "damon"),
                         ["agy", "mcp", "add", "--env", "OUIJA_ME=damon", "ouija", "--", "-launcher", "mcp"])

    def test_auto_configures_all_detected_clients_from_stock_example(self):
        result = self.connect("--auto")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        agents = self.agents()
        self.assertEqual(list(agents), ["damon", "turing", "feynman", "ada", "medusa", "lilith", "izevel"])
        self.assertEqual([agents[name]["command"] for name in ("damon", "turing", "feynman", "ada")],
                         [str(self.bin / name) for name in ("claude", "codex", "opencode", "agy")])
        self.assertTrue(config.is_placeholder(agents["medusa"]["command"]))
        self.assertEqual(json.loads(self.conf.read_text())["shells"], json.loads(self.orig)["shells"])
        self.assertFalse(any("OUIJA_ME" in call for call in self.calls()))
        for client in ("claude", "codex", "agy"):
            self.assertTrue(any(call.startswith(f"{client} mcp add ") for call in self.calls()))
        self.assertEqual(self.conf.with_suffix(".json.bak").read_text(), self.orig)

    def test_auto_migrates_unedited_old_config_to_the_full_board(self):
        original = json.loads(OLD_STOCK)          # the previous shipped example (four DAE windows), renamed by the user
        for agent, name in zip(original["agents"], ("agent-a", "agent-b", "agent-c", "shell")):
            agent["id"] = agent["window"] = name
        self.conf.write_text(json.dumps(original))
        for client in ("claude", "codex", "opencode"):
            (self.bin / client).unlink()

        result = self.connect()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(list(self.agents()), ["damon", "turing", "feynman", "ada", "medusa", "lilith", "izevel"])
        self.assertTrue(config.is_placeholder(self.agents()["turing"]["command"]))
        self.assertEqual(self.agents()["damon"]["command"], str(self.bin / "agy"))
        self.assertEqual(json.loads(self.conf.with_suffix(".json.bak").read_text()), original)

    def test_auto_continues_after_failure_and_retries_without_renumbering(self):
        self.env["FAIL_CLIENT"] = "codex"
        first = self.connect()
        self.assertEqual(first.returncode, 1)
        self.assertIn("Failed: codex", first.stderr)
        self.assertIn("Ready: claude, opencode, agy", first.stdout)
        slots = {key: agent["command"] for key, agent in self.agents().items()
                 if not config.is_placeholder(agent["command"])}
        self.assertEqual(list(slots), ["damon", "turing", "feynman"])
        del self.env["FAIL_CLIENT"]
        result = self.connect()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({key: self.agents()[key]["command"] for key in slots}, slots)
        self.assertEqual(self.agents()["ada"]["command"], str(self.bin / "codex"))

    def test_auto_keeps_older_managed_slot_and_alias_when_adding_client(self):
        data = json.loads(self.orig)
        del data["shells"]
        old = {"id": "agent-1", "window": "agent-1", "aliases": ["a1"],
               "command": str(self.bin / "claude"), "cwd": "~"}
        data["agents"] = [old]
        raw = json.dumps(data)
        self.conf.write_text(raw)
        self.conf.with_name(self.conf.name + ".ouija-auto").write_text(connect.fingerprint(raw))

        result = self.connect()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.agents()["agent-1"], old)
        self.assertEqual(self.agents()["damon"]["aliases"], [])
        self.assertEqual(self.agents()["damon"]["command"], str(self.bin / "codex"))

    def test_auto_preserves_an_edited_placeholder_config(self):
        data = json.loads(self.orig)
        data["agents"][0]["cwd"] = "/my/work"
        edited = json.dumps(data)
        self.conf.write_text(edited)

        result = self.connect("--auto")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("kept your existing config", result.stdout)
        self.assertEqual(self.conf.read_text(), edited)
        self.assertEqual(self.calls(), [])

    def test_dry_run_changes_nothing(self):
        r = self.connect("--client", "claude", "--agent", "damon", "--yes", "--dry-run")
        self.assertIn("dry run", r.stdout)
        self.assertEqual(self.conf.read_text(), self.orig)
        self.assertFalse(any(" add " in c for c in self.calls()))

    def test_bad_input(self):
        self.assertEqual(self.connect("--client", "claude", "--as", "nobody", "--yes").returncode, 2)
        self.assertEqual(self.connect("--client", "notaclient").returncode, 2)
        self.env["PATH"] = "/usr/bin:/bin"
        r = self.connect("--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no supported agent CLI found", r.stderr)
        r = self.connect("--client", "claude", "--yes")                              # CLI missing: snippet, no crash
        self.assertEqual(r.returncode, 1)
        self.assertIn("claude mcp add", r.stdout)

    def test_creates_config_when_missing(self):
        self.conf.unlink()
        r = self.connect("--client", "claude", "--agent", "damon", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("created", r.stdout)
        self.assertIn("claude", self.agents()["damon"]["command"])

    def test_update_agent_command_unit(self):
        connect.update_agent_command(self.conf, "feynman", "tool --x")
        self.assertEqual(self.agents()["feynman"]["command"], "tool --x")
        self.assertEqual(Path(str(self.conf) + ".bak").read_text(), self.orig)
        with self.assertRaises(config.ConfigError):
            connect.update_agent_command(self.conf, "ghost", "x")
        self.assertEqual(self.agents()["feynman"]["command"], "tool --x")


def shlex_quote(s):
    import shlex
    return shlex.quote(s)


if __name__ == "__main__":
    unittest.main()
