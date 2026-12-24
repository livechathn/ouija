"""End-to-end tests. They use a throwaway tmux server (tmux -L <random socket>); real sessions are never touched.

Run:  python3 -m unittest discover -s tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ouija import bus, chat, config, session, tmuxio  # noqa: E402

HAVE_TMUX = shutil.which("tmux") is not None


def make_config(path, **over):
    data = {"session": "room", "human": "human", "human_window": "hroom",
            "agents": [{"id": "agent-a", "window": "agent-a", "aliases": ["a"]},
                       {"id": "agent-b", "window": "agent-b", "aliases": ["b"]}]}
    data.update(over)
    Path(path).write_text(json.dumps(data))
    return data


class Base(unittest.TestCase):
    """Isolated env: temp config/state, dedicated tmux socket, no inherited TMUX variables."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ouija-test-")
        self.sock = "ouija-test-" + uuid.uuid4().hex[:10]
        self.saved = dict(os.environ)
        for k in ("TMUX", "TMUX_PANE", "OUIJA_ME", "OUIJA_SESSION"):
            os.environ.pop(k, None)
        os.environ.update(OUIJA_CONFIG=os.path.join(self.tmp, "agents.json"), OUIJA_STATE=os.path.join(self.tmp, "state"),
                          OUIJA_SOCKET=self.sock, OUIJA_CONFIRM_TIMEOUT="5")
        make_config(os.environ["OUIJA_CONFIG"])

    def tearDown(self):
        subprocess.run(["tmux", "-L", self.sock, "kill-server"], capture_output=True)
        os.environ.clear()
        os.environ.update(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start_room(self, b_cmd="cat"):
        rc, out = tmuxio.run("new-session", "-d", "-s", "room", "-n", "agent-a", "cat")
        self.assertEqual(rc, 0, out)
        rc, out = tmuxio.run("new-window", "-t", "=room:", "-n", "agent-b", b_cmd)
        self.assertEqual(rc, 0, out)
        time.sleep(0.5)  # let the panes start

    def pane(self, window):
        return tmuxio.list_windows("room")[window]["pane"]


class ConfigTests(Base):
    def bad(self, **over):
        with self.assertRaises(config.ConfigError):
            config.validate(dict(make_config(os.environ["OUIJA_CONFIG"]), **over))

    def test_valid_example_config(self):
        cfg = config.load(ROOT / "examples" / "agents.json")
        self.assertEqual([a.id for a in cfg.agents], ["damon", "turing", "feynman", "ada", "medusa", "lilith", "izevel"])
        self.assertEqual(cfg.resolve("A1")[1].id, "damon")      # alias, case-insensitive
        self.assertEqual(cfg.resolve("human")[0], "human")

    def test_rejections(self):
        self.bad(agents=[])
        self.bad(agents="x")
        self.bad(session="bad name;")
        self.bad(human="Bad Name")
        self.bad(agents=[{"id": "x"}, {"id": "x", "window": "y"}])                       # duplicate id
        self.bad(agents=[{"id": "x", "window": "w"}, {"id": "y", "window": "w"}])        # duplicate window
        self.bad(agents=[{"id": "x", "aliases": ["human"]}])                             # alias = human name
        self.bad(agents=[{"id": "all"}])                                                 # reserved
        self.bad(agents=[{"id": "x", "window": "a;b"}])                                  # bad window
        self.bad(agents=[{"id": "x", "aliases": "nope"}])

    def test_missing_and_broken_file(self):
        with self.assertRaises(config.ConfigError):
            config.load(Path(self.tmp) / "nope.json")
        Path(self.tmp, "broken.json").write_text("{not json")
        with self.assertRaises(config.ConfigError):
            config.load(Path(self.tmp) / "broken.json")

    def test_env_paths(self):
        self.assertEqual(config.config_path(), Path(os.environ["OUIJA_CONFIG"]))
        self.assertEqual(config.state_dir(), Path(os.environ["OUIJA_STATE"]))


class SanitizeTests(unittest.TestCase):
    def test_single_line_no_control(self):
        out = bus.sanitize("hello\nworld\r\n\x1b[31mred\x00\x07\ttab")
        self.assertNotIn("\n", out)
        self.assertNotRegex(out, r"[\x00-\x1f\x7f]")
        self.assertIn("hello world", out)

    def test_length_cap(self):
        self.assertEqual(len(bus.sanitize("x" * 20000)), bus.MAX_TEXT)

    def test_mention_parsing(self):
        cfg = config.load(ROOT / "examples" / "agents.json")
        self.assertEqual(chat.parse(cfg, "@a1 hi there"), (["damon"], "@a1 hi there"))
        t, text = chat.parse(cfg, "@a1 @turing hi")
        self.assertEqual(t, ["damon", "turing"])
        self.assertEqual(chat.parse(cfg, "@all go")[0], ["damon", "turing", "feynman", "ada", "medusa", "lilith", "izevel"])
        self.assertEqual(chat.parse(cfg, "@a1")[1], "")
        self.assertEqual(chat.parse(cfg, "no mention")[0], [])
        self.assertEqual(chat.parse(cfg, "mail me at x@nobody.org")[0], [])


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class BusTests(Base):
    def test_delivery_and_confirmation(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        res = bus.tool_say({"to": "b", "text": "ping from a"})
        self.assertTrue(res.startswith("Delivered to agent-b"), res)
        self.assertIn("confirmed", res)
        _, text = tmuxio.pane_text(self.pane("agent-b"))
        self.assertIn("[from agent-a | hop 1] ping from a", text)
        _, other = tmuxio.pane_text(self.pane("agent-a"))
        self.assertNotIn("ping from a", other)                  # nothing leaked to the sender's pane

    def test_unconfirmed_when_target_swallows(self):
        # echo off + output discarded: the paste arrives but is never displayed
        self.start_room(b_cmd="sh -c 'stty -echo; exec cat >/dev/null'")
        os.environ["OUIJA_ME"] = "agent-a"
        os.environ["OUIJA_CONFIRM_TIMEOUT"] = "1"
        res = bus.tool_say({"to": "agent-b", "text": "anyone there"})
        self.assertIn("NOT seen", res)
        self.assertTrue(res.startswith("SENT"), res)

    def test_unknown_target_refused(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        with self.assertRaisesRegex(bus.OuijaError, "unknown target"):
            bus.tool_say({"to": "mallory", "text": "hi"})
        self.assertEqual(bus.history(), [])

    def test_self_and_empty_refused(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        with self.assertRaisesRegex(bus.OuijaError, "yourself"):
            bus.tool_say({"to": "a", "text": "hi"})
        with self.assertRaisesRegex(bus.OuijaError, "missing text"):
            bus.tool_say({"to": "b", "text": " \n\t "})

    def test_injection_is_flattened(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        bus.tool_say({"to": "b", "text": "line1\nline2\x1b[2Jboom"})
        _, text = tmuxio.pane_text(self.pane("agent-b"))
        self.assertIn("line1 line2 [2Jboom", text.replace("\x1b", " "))
        self.assertEqual(len(bus.history()), 1)
        self.assertNotIn("\n", bus.history()[0]["text"])

    def test_history_and_inbox(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        bus.tool_say({"to": "agent-b", "text": "one"})
        bus.tool_say({"to": "human", "text": "for the human"})
        lines = (Path(os.environ["OUIJA_STATE"]) / "bus.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(x)["to"] for x in lines], ["agent-b", "human"])
        self.assertEqual(set(json.loads(lines[0])), {"ts", "from", "to", "hop", "text"})
        os.environ["OUIJA_ME"] = "agent-b"
        inbox = bus.tool_inbox({})
        self.assertIn("agent-a -> agent-b", inbox)
        self.assertNotIn("for the human", inbox)
        os.environ["OUIJA_ME"] = "human"
        self.assertIn("for the human", bus.tool_inbox({}))

    def test_human_target_injects_nothing(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        res = bus.tool_say({"to": "human", "text": "secret-token-123"})
        self.assertIn("nothing was typed", res)
        for w in ("agent-a", "agent-b"):
            self.assertNotIn("secret-token-123", tmuxio.pane_text(self.pane(w))[1])

    def test_hop_counter(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        bus.tool_say({"to": "b", "text": "first"})
        os.environ["OUIJA_ME"] = "agent-b"
        res = bus.tool_say({"to": "a", "text": "reply"})
        self.assertIn("hop 2", res)

    def test_identity_from_tmux_window(self):
        self.start_room()
        os.environ["TMUX_PANE"] = self.pane("agent-b")
        self.assertEqual(bus.whoami(config.load()), "agent-b")
        os.environ["TMUX_PANE"] = "%99999"
        self.assertEqual(bus.whoami(config.load()), "unknown")

    def test_who(self):
        self.start_room()
        os.environ["OUIJA_ME"] = "agent-a"
        out = bus.tool_who({})
        self.assertIn("agent-a (you): alive", out)
        self.assertIn("agent-b: alive", out)
        self.assertIn("human (human)", out)

    def test_no_session(self):
        os.environ["OUIJA_ME"] = "agent-a"
        self.assertIn("No tmux server is running", bus.tool_who({}))

    def test_mcp_stdio_roundtrip(self):
        self.start_room()
        env = dict(os.environ, OUIJA_ME="agent-a")
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "say", "arguments": {"to": "b", "text": "via mcp"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "say", "arguments": {"to": "zzz", "text": "x"}}}]
        p = subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), "mcp"], input="\n".join(map(json.dumps, reqs)) + "\n",
                           capture_output=True, text=True, env=env, timeout=30)
        out = {r["id"]: r for r in map(json.loads, p.stdout.splitlines())}
        self.assertEqual({t["name"] for t in out[2]["result"]["tools"]}, {"who", "say", "inbox", "check"})
        self.assertIn("Delivered to agent-b", out[3]["result"]["content"][0]["text"])
        self.assertTrue(out[4]["result"]["isError"])


class McpProtocolTests(unittest.TestCase):
    def test_stdio_replies_to_requests_and_skips_notifications(self):
        requests = [
            {"id": "init", "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"method": "notifications/initialized"},
            {"method": "ping"},
            {"id": 0, "method": "ping"},
            {"id": "unknown", "method": "resources/list"},
            {"id": "unhandled-notification", "method": "notifications/unknown"},
            {"id": "bad", "method": "initialize", "params": ["invalid"]},
            {"id": "tools", "method": "tools/list"},
        ]
        result = subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), "mcp"],
                                input="".join(json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([reply["id"] for reply in replies],
                         [r["id"] for r in requests if "id" in r])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(replies[1]["result"], {})
        self.assertEqual([reply["error"]["code"] for reply in replies[2:5]], [-32601, -32601, -32603])
        self.assertIn("tools", replies[-1]["result"])


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class LauncherTests(Base):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), *args], capture_output=True, text=True,
                              env=os.environ.copy(), timeout=30)

    def test_up_and_down(self):
        make_config(os.environ["OUIJA_CONFIG"], agents=[
            {"id": "agent-a", "window": "agent-a", "command": "cat"}, {"id": "agent-b", "window": "agent-b", "command": "cat"}])
        r = self.run_cli("up", "--no-attach")
        self.assertEqual(r.returncode, 0, r.stderr)
        time.sleep(0.8)
        self.assertEqual(sorted(tmuxio.list_windows("room")), ["agent-a", "agent-b", "hroom"])
        self.assertIn("is running", self.run_cli("up", "--no-attach").stdout)    # idempotent
        # launched windows carry their identity: a message sent from the human room reaches agent-b
        os.environ["OUIJA_ME"] = "human"
        self.assertTrue(bus.tool_say({"to": "agent-b", "text": "hello from up"}).startswith("Delivered"))
        r = self.run_cli("down")
        self.assertIn("stopped", r.stdout)
        self.assertIsNone(tmuxio.list_windows("room"))

    def test_human_room_displays_and_sends_bracketed_paste(self):
        make_config(os.environ["OUIJA_CONFIG"], agents=[
            {"id": "DAE1", "window": "DAE1", "command": "cat"}])
        r = self.run_cli("up", "--no-attach")
        self.assertEqual(r.returncode, 0, r.stderr)
        human = self.pane("hroom")
        agent = self.pane("DAE1")

        def pane_contains(pane, expected):
            deadline = time.monotonic() + 6
            while True:
                text = tmuxio.pane_text(pane)[1]
                if expected in text:
                    return text
                if time.monotonic() >= deadline:
                    self.fail(f"{expected!r} did not appear in the pane:\n{text}")
                time.sleep(0.1)

        frame = pane_contains(human, "you ▸")
        self.assertIn("DAE1", "\n".join(frame.splitlines()[:8]))
        self.assertEqual(tmuxio.paste(human, "@DAE1 first line\nsecond line")[0], 0)
        pane_contains(human, "you ▸ @DAE1 first line second line")
        self.assertNotIn("second line", tmuxio.pane_text(agent)[1])
        self.assertEqual(tmuxio.run("send-keys", "-t", human, "Enter")[0], 0)
        pane_contains(agent, "first line second line")
        os.environ["OUIJA_ME"] = "dae1"
        self.assertTrue(bus.tool_say({"to": "human", "text": "room received"}).startswith("Left for human"))
        pane_contains(human, "room received")

    def test_up_rejects_bad_config(self):
        Path(os.environ["OUIJA_CONFIG"]).write_text('{"agents": []}')
        r = self.run_cli("up", "--no-attach")
        self.assertEqual(r.returncode, 1)
        self.assertIn("agents", r.stderr)

    def test_doctor_smoke(self):
        r = self.run_cli("doctor", "--smoke")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[ok] smoke: Delivered", r.stdout)
        self.assertFalse(tmuxio.have_tmux() and subprocess.run(
            ["tmux", "-L", self.sock, "ls"], capture_output=True).returncode == 0)

    def test_install_hint(self):
        from ouija import cli
        self.assertEqual(cli.install_hint(False, False), "")
        self.assertIn("tmux", cli.install_hint(False, True))

    def test_doctor(self):
        r = self.run_cli("doctor")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for needle in ("[ok] python", "[ok] tmux", "[ok] config", "claude mcp add", "opencode", "mcp_servers.ouija"):
            self.assertIn(needle, r.stdout)
        os.environ["OUIJA_CONFIG"] = os.path.join(self.tmp, "missing.json")
        r = self.run_cli("doctor")
        self.assertEqual(r.returncode, 1)
        self.assertIn("[FAIL] config", r.stdout)


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class SnapshotTests(Base):
    def setUp(self):
        super().setUp()
        self.dir_a = os.path.realpath(tempfile.mkdtemp(prefix="ouija-cwd-a-"))
        self.dir_b = os.path.realpath(tempfile.mkdtemp(prefix="ouija-cwd-b-"))
        self.cfgdata = make_config(os.environ["OUIJA_CONFIG"], last_lines=50, agents=[
            {"id": "agent-a", "window": "agent-a", "cwd": self.dir_a, "command": "echo FRESH-A; exec cat"},
            {"id": "agent-b", "window": "agent-b", "cwd": self.dir_b, "command": "echo FRESH-B; exec cat",
             "resume": "echo RESUMED-B; exec cat"}])

    def tearDown(self):
        super().tearDown()
        shutil.rmtree(self.dir_a, ignore_errors=True)
        shutil.rmtree(self.dir_b, ignore_errors=True)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), *args], capture_output=True, text=True,
                              env=os.environ.copy(), timeout=60)

    def windows(self):
        return sorted((tmuxio.list_windows("room") or {}))

    def text(self, w):
        return tmuxio.pane_text(self.pane(w))[1]

    def kill_server(self):
        subprocess.run(["tmux", "-L", self.sock, "kill-server"], capture_output=True)
        time.sleep(0.3)

    def snap(self):
        return json.loads(session.snap_path().read_text())

    def test_save_kill_restore(self):
        self.assertEqual(self.cli("up", "--no-attach").returncode, 0)
        time.sleep(0.8)
        self.assertIn("FRESH-A", self.text("agent-a"))
        # user-made state: a renamed extra window in another dir, and a split pane
        tmuxio.run("new-window", "-t", "=room:", "-n", "scratch", "-c", self.dir_b)
        tmuxio.run("split-window", "-d", "-t", "=room:=agent-a", "-c", self.dir_b)
        time.sleep(0.5)
        self.assertEqual(self.cli("save").returncode, 0)
        before = self.snap()
        self.kill_server()
        self.assertEqual(self.windows(), [])
        r = self.cli()                               # bare `ouija`: restores, then tries to attach (no tty here)
        self.assertIn("restored session 'room'", r.stdout, r.stdout + r.stderr)
        time.sleep(0.8)
        self.assertEqual(self.windows(), ["agent-a", "agent-b", "hroom", "scratch"])
        after = session.capture(config.load())
        self.assertEqual([w["name"] for w in after["windows"]], [w["name"] for w in before["windows"]])   # order kept
        panes = {w["name"]: [os.path.realpath(p["cwd"]) for p in w["panes"]] for w in after["windows"]}
        self.assertEqual(panes["agent-a"], [self.dir_a, self.dir_b])                                    # cwd + split
        self.assertEqual(panes["agent-b"], [self.dir_b])
        self.assertEqual(panes["scratch"], [self.dir_b])
        self.assertIn("FRESH-A", self.text("agent-a"))                                                   # no resume: command
        self.assertIn("RESUMED-B", self.text("agent-b"))                                                 # resume wins
        self.assertNotIn("FRESH-B", self.text("agent-b"))
        self.assertEqual(self.text("scratch").count("RESUMED"), 0)

    def test_idempotent_no_duplicates(self):
        self.cli("up", "--no-attach")
        n = len(tmuxio.run("list-windows", "-t", "=room", "-F", "#{window_id}")[1].splitlines())
        r = self.cli("up", "--no-attach")
        self.assertIn("is running", r.stdout)
        self.assertEqual(len(tmuxio.run("list-windows", "-t", "=room", "-F", "#{window_id}")[1].splitlines()), n)

    def test_up_repairs_shell_only_session_in_place(self):
        rc, output = tmuxio.run("new-session", "-d", "-s", "room", "-n", "shell", "cat")
        self.assertEqual(rc, 0, output)
        shell = self.pane("shell")

        result = self.cli("up", "--no-attach")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("repaired session 'room': added hroom, agent-a, agent-b", result.stdout)
        self.assertEqual(self.windows(), ["agent-a", "agent-b", "hroom", "shell"])
        self.assertEqual(self.pane("shell"), shell)
        self.assertIn("hroom", [w["name"] for w in self.snap()["windows"] if w["active"]])

        result = self.cli("up", "--no-attach")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("repaired", result.stdout)
        self.assertEqual(self.windows(), ["agent-a", "agent-b", "hroom", "shell"])

    def test_up_adds_only_missing_agents_and_keeps_active_pane(self):
        self.assertEqual(self.cli("up", "--no-attach").returncode, 0)
        room = self.pane("hroom")
        survivor = self.pane("agent-a")
        old = self.pane("agent-b")
        self.assertEqual(tmuxio.run("kill-pane", "-t", old)[0], 0)
        self.assertEqual(tmuxio.run("select-window", "-t", survivor)[0], 0)

        result = self.cli("up", "--no-attach")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("repaired session 'room': added agent-b", result.stdout)
        self.assertEqual(self.pane("hroom"), room)
        self.assertEqual(self.pane("agent-a"), survivor)
        self.assertNotEqual(self.pane("agent-b"), old)
        self.assertIn("agent-a", [w["name"] for w in self.snap()["windows"] if w["active"]])

    def test_down_keeps_good_snapshot_when_live_session_has_no_room(self):
        self.assertEqual(self.cli("up", "--no-attach").returncode, 0)
        good = session.snap_path().read_bytes()
        self.kill_server()
        rc, output = tmuxio.run("new-session", "-d", "-s", "room", "-n", "shell", "cat")
        self.assertEqual(rc, 0, output)

        result = self.cli("down")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no human room window 'hroom'", result.stdout)
        self.assertEqual(session.snap_path().read_bytes(), good)
        self.assertEqual(self.windows(), [])

    def test_legacy_roomless_snapshot_falls_back_to_config(self):
        rc, output = tmuxio.run("new-session", "-d", "-s", "room", "-n", "shell", "cat")
        self.assertEqual(rc, 0, output)
        snapshot = session.snap_path()
        snapshot.write_text(json.dumps(session.capture(config.load())))
        self.kill_server()

        result = self.cli("up", "--no-attach")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ignoring layout.json: no human room window 'hroom'", result.stdout)
        self.assertEqual(self.windows(), ["agent-a", "agent-b", "hroom"])
        self.assertFalse(snapshot.with_name("layout.json.bak").exists())

    def test_missing_cwd_falls_back_to_home(self):
        self.cli("up", "--no-attach")
        tmuxio.run("new-window", "-t", "=room:", "-n", "gone", "-c", self.dir_a)
        time.sleep(0.4)
        self.cli("save")
        self.kill_server()
        shutil.rmtree(self.dir_a)
        r = self.cli("up", "--no-attach")
        self.assertIn("is gone; using home", r.stdout, r.stdout + r.stderr)
        self.assertIn("gone", self.windows())

    def test_snapshot_private_and_backup(self):
        self.cli("up", "--no-attach")
        self.assertEqual(oct(session.snap_path().stat().st_mode & 0o777), "0o600")
        tmuxio.run("new-window", "-t", "=room:", "-n", "second")
        deadline = time.time() + 15                       # the after-new-window hook saves by itself
        while time.time() < deadline and "second" not in session.snap_path().read_text():
            time.sleep(0.3)
        first_names = ["hroom", "agent-a", "agent-b"]
        self.assertIn("unchanged", self.cli("save").stdout)
        bak = session.snap_path().with_name("layout.json.bak")
        self.assertTrue(bak.exists())
        self.assertEqual(oct(bak.stat().st_mode & 0o777), "0o600")
        self.assertNotIn("second", [w["name"] for w in json.loads(bak.read_text())["windows"]])
        self.assertIn("second", [w["name"] for w in self.snap()["windows"]])
        self.assertNotIn("second", first_names)

    def test_never_saves_empty_over_good(self):
        self.cli("up", "--no-attach")
        good = session.snap_path().read_text()
        self.kill_server()
        r = self.cli("save")
        self.assertIn("nothing to save", r.stdout)
        self.assertEqual(session.snap_path().read_text(), good)

    def test_down_keeps_layout_and_forget_drops_it(self):
        self.cli("up", "--no-attach")
        time.sleep(0.5)
        self.cli("down")
        time.sleep(0.5)
        self.assertEqual(sorted(w["name"] for w in self.snap()["windows"]), ["agent-a", "agent-b", "hroom"])
        self.cli("down", "--forget")
        self.assertFalse(session.snap_path().exists())

    def test_corrupt_snapshot_falls_back_to_config(self):
        self.cli("up", "--no-attach")
        self.kill_server()
        session.snap_path().write_text("{ this is not json")
        r = self.cli("up", "--no-attach")
        self.assertIn("corrupt", r.stdout)
        self.assertIn("created session 'room' from the config", r.stdout)
        time.sleep(0.5)
        self.assertEqual(self.windows(), ["agent-a", "agent-b", "hroom"])
        self.assertIn("FRESH-A", self.text("agent-a"))

    def test_corrupt_snapshot_uses_backup_when_good(self):
        self.cli("up", "--no-attach")
        tmuxio.run("new-window", "-t", "=room:", "-n", "second")
        time.sleep(0.4)
        self.cli("save")                                  # now layout.json has 'second', .bak does not
        self.kill_server()
        session.snap_path().write_text("garbage")
        r = self.cli("up", "--no-attach")
        self.assertIn("previous snapshot", r.stdout)
        self.assertIn("restored session", r.stdout)

    def test_snapshot_from_other_session_refused(self):
        self.cli("up", "--no-attach")
        self.kill_server()
        data = self.snap()
        data["session"] = "someone-else"
        session.snap_path().write_text(json.dumps(data))
        r = self.cli("up", "--no-attach")
        self.assertIn("belongs to session 'someone-else'", r.stdout)
        self.assertIn("created session", r.stdout)

    def test_hook_fires_on_detach(self):
        self.cli("up", "--no-attach")
        time.sleep(0.5)
        tmuxio.run("new-window", "-t", "=room:", "-n", "hooked")      # fires after-new-window itself
        deadline = time.time() + 15
        while time.time() < deadline and "hooked" not in session.snap_path().read_text():
            time.sleep(0.3)
        self.assertIn("hooked", session.snap_path().read_text(), "after-new-window hook did not save")
        # client-detached: attach a control-mode client (needs no tty), then detach it
        session.snap_path().unlink()
        p = subprocess.Popen(["tmux", "-L", self.sock, "-C", "attach", "-t", "=room"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
        time.sleep(1)
        p.stdin.write("detach\n")
        p.stdin.flush()
        p.stdin.close()
        p.wait(timeout=10)
        deadline = time.time() + 15
        while time.time() < deadline and not session.snap_path().exists():
            time.sleep(0.3)
        self.assertTrue(session.snap_path().exists(), "client-detached hook did not save")

    def test_last_lines_readable_not_injected(self):
        self.cli("up", "--no-attach")
        time.sleep(0.8)
        self.cli("save")
        r = self.cli("last", "agent-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FRESH-A", r.stdout)
        self.assertEqual(oct((session.snap_path().parent / "last" / "agent-a.txt").stat().st_mode & 0o777), "0o600")
        self.assertEqual(self.cli("last", "../etc/passwd").returncode, 1)
        self.kill_server()
        self.cli("up", "--no-attach")
        time.sleep(0.8)
        self.assertEqual(self.text("agent-b").count("FRESH-A"), 0)       # nothing replayed anywhere

    def test_resume_config_validation(self):
        with self.assertRaises(config.ConfigError):
            config.validate({"agents": [{"id": "x", "resume": 5}]})
        with self.assertRaises(config.ConfigError):
            config.validate({"agents": [{"id": "x"}], "last_lines": 99999})


FAKE_TMUX_DENIED = "#!/bin/sh\necho 'error connecting to /private/tmp/x/default (Operation not permitted)' >&2\nexit 1\n"


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class DiagnosticsTests(Base):
    def test_b_no_session_lists_others(self):
        tmuxio.run("new-session", "-d", "-s", "other", "cat")
        os.environ["OUIJA_ME"] = "agent-a"
        out = bus.tool_who({})
        self.assertIn("no session named 'room'", out)
        self.assertIn("other", out)
        with self.assertRaisesRegex(bus.OuijaError, "no session named"):
            bus.tool_say({"to": "agent-b", "text": "hi"})

    def test_a_no_server(self):
        os.environ["OUIJA_ME"] = "agent-a"
        self.assertEqual(diag_kind(), "no_server")
        with self.assertRaisesRegex(bus.OuijaError, "No tmux server is running"):
            bus.tool_say({"to": "agent-b", "text": "hi"})

    def test_c_socket_denied(self):
        fake = Path(self.tmp, "fakebin")
        fake.mkdir()
        (fake / "tmux").write_text(FAKE_TMUX_DENIED)
        (fake / "tmux").chmod(0o755)
        os.environ["PATH"] = str(fake) + os.pathsep + os.environ["PATH"]
        os.environ["OUIJA_ME"] = "agent-a"
        self.assertEqual(diag_kind(), "denied")
        out = bus.tool_who({})
        self.assertIn("sandbox", out)
        self.assertIn("client-specific", out)
        self.assertIn("has not been verified", out)
        self.assertIn("not recommended", out)
        self.assertNotIn("No tmux server", out)
        with self.assertRaisesRegex(bus.OuijaError, "Operation not permitted"):
            bus.tool_say({"to": "agent-b", "text": "hi"})
        self.assertIn("tmux socket", subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), "doctor"],
                                                    capture_output=True, text=True, env=os.environ.copy()).stdout)

    def test_d_identity_unknown(self):
        self.start_room()
        out = bus.tool_who({})
        self.assertIn("I am unknown", out)
        self.assertIn("cannot tell who I am", out)
        with self.assertRaisesRegex(bus.OuijaError, "cannot tell who I am"):
            bus.tool_say({"to": "agent-b", "text": "hi"})
        self.assertEqual(bus.history(), [])

    def test_check_report_and_tool(self):
        self.start_room()
        os.environ["TMUX_PANE"] = self.pane("agent-a")
        text, ok = bus.check_report(config.load())
        self.assertTrue(ok, text)
        self.assertIn("Identity: agent-a (from tmux window 'agent-a')", text)
        self.assertIn("agent-b: alive", text)
        self.assertIn("Room: room", bus.tool_check({}))

    def test_check_cli_and_send_test(self):
        def cli(*a):
            return subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), *a], capture_output=True, text=True,
                                  env=os.environ.copy(), timeout=60)
        r = cli("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("No tmux server is running", r.stdout)
        self.start_room()
        r = cli("check", "--send-test", "agent-b")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Delivered to agent-b", r.stdout)
        self.assertIn("[from human | hop 1] ouija check: test message", tmuxio.pane_text(self.pane("agent-b"))[1])
        self.assertEqual(cli("check", "--send-test", "nobody").returncode, 1)
        # plain `check` never sends anything
        n = len(bus.history())
        cli("check")
        self.assertEqual(len(bus.history()), n)

    def test_placeholder_warning_and_example(self):
        ex = json.loads((ROOT / "examples" / "agents.json").read_text())
        self.assertEqual(sum("PLACEHOLDER" in a["command"] for a in ex["agents"]), 7)
        Path(os.environ["OUIJA_CONFIG"]).write_text((ROOT / "examples" / "agents.json").read_text())
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "ouija"), "up", "--no-attach"], capture_output=True,
                           text=True, env=os.environ.copy(), timeout=60)
        self.assertIn("agent 'damon' still has a placeholder", r.stdout)
        self.assertIn("ouija connect", r.stdout)
        self.assertTrue(config.placeholder_agents(config.load()))


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class LayoutTests(Base):
    def build(self, base_index=None, **over):
        data = make_config(os.environ["OUIJA_CONFIG"], **over)
        if base_index is not None:           # a user whose tmux.conf says base-index 1
            tmuxio.run("start-server")
            tmuxio.run("set-option", "-g", "base-index", str(base_index))
        cfg = config.load()
        session.ensure(cfg, lambda m: None)
        return cfg, data

    def panes(self):
        rc, out = tmuxio.run("list-panes", "-s", "-t", "=room", "-F",
                             "#{window_index}\t#{window_name}\t#{pane_id}\t#{@ouija_me}")
        self.assertEqual(rc, 0, out)
        return [l.split("\t") for l in out.splitlines()]

    def test_example_has_seven_spirits_and_two_plain_shells(self):
        shutil.copy(ROOT / "examples" / "agents.json", os.environ["OUIJA_CONFIG"])
        cfg = config.load()
        self.assertEqual(len(cfg.agents), 7)
        self.assertEqual(chat.parse(cfg, "@all hi")[0], ["damon", "turing", "feynman", "ada", "medusa", "lilith", "izevel"])
        self.assertIsNone(cfg.resolve("shell-8"))
        self.assertEqual([shell.cwd for shell in cfg.shells], ["~"] * 2)
        self.assertEqual([i["cmd"] for i in session._config_items(cfg)[8:]], [""] * 2)
        session.ensure(cfg, lambda m: None)
        rc, out = tmuxio.run("list-windows", "-t", "=" + cfg.session, "-F", "#{window_index}:#{window_name}")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines(), ["0:room", "1:damon", "2:turing", "3:feynman", "4:ada", "5:medusa", "6:lilith", "7:izevel"]
                         + [f"{i}:shell-{i}" for i in range(8, 10)])

    def test_window_zero_with_base_index_one(self):
        self.build(base_index=1)
        rc, out = tmuxio.run("list-windows", "-t", "=room", "-F", "#{window_index}:#{window_name}")
        self.assertEqual(out.splitlines(), ["0:hroom", "1:agent-a", "2:agent-b"])

    def test_window_zero_with_base_index_one_and_defaults_off(self):
        self.build(base_index=1, tmux_defaults=False)
        rc, out = tmuxio.run("list-windows", "-t", "=room", "-F", "#{window_index}:#{window_name}")
        self.assertEqual(out.splitlines(), ["0:hroom", "1:agent-a", "2:agent-b"])

    def test_pane_option_border_and_env_incl_splits(self):
        cfg, _ = self.build()
        tmuxio.run("split-window", "-d", "-t", "=room:agent-a", "cat")      # a user split is not tagged; ours are
        snap = session.capture(cfg)
        for w in snap["windows"]:
            if w["name"] == "agent-b":
                w["panes"].append({"cwd": str(Path.home())})
                w["layout"] = ""
        session.save(cfg)
        tmuxio.run("kill-server")
        d = json.loads(session.snap_path().read_text())
        for w in d["windows"]:
            if w["name"] == "agent-b":
                w["panes"].append({"cwd": str(Path.home())})
        session.snap_path().write_text(json.dumps(d))
        session.ensure(config.load(), lambda m: None)
        time.sleep(0.8)
        rows = [r for r in self.panes() if r[1] == "agent-b"]
        self.assertEqual(len(rows), 2)
        for _, _, pane, me in rows:
            self.assertEqual(me, "agent-b")
            tmuxio.run("send-keys", "-t", pane, "echo ME=$OUIJA_ME/$OUIJA_SESSION/$(basename $OUIJA_CONFIG)", "Enter")
        time.sleep(0.8)
        for _, _, pane, _ in rows:
            self.assertIn("ME=agent-b/room/agents.json", tmuxio.pane_text(pane)[1])
        self.assertIn(("0", "hroom", "human"), [(r[0], r[1], r[3]) for r in self.panes()])
        rc, out = tmuxio.run("show-options", "-w", "-v", "-t", "=room:agent-b", "pane-border-status")
        self.assertEqual(out, "top")
        rc, out = tmuxio.run("show-options", "-w", "-v", "-t", "=room:agent-b", "pane-border-format")
        self.assertIn("@ouija_me", out)

    def test_repair_keeps_indices_and_removes_leftover_placeholder(self):
        cfg, _ = self.build(base_index=1)
        tmuxio.run("new-window", "-d", "-t", "=room:", "-n", "ouija-init", "sleep 600")
        tmuxio.run("kill-window", "-t", "=room:agent-a")
        session.ensure(cfg, lambda m: None)
        rc, out = tmuxio.run("list-windows", "-t", "=room", "-F", "#{window_index}:#{window_name}")
        self.assertEqual(out.splitlines(), ["0:hroom", "1:agent-a", "2:agent-b"])
        # an index taken by a user window: the missing agent is appended instead of failing
        tmuxio.run("kill-window", "-t", "=room:agent-b")
        tmuxio.run("new-window", "-d", "-t", "=room:2", "-n", "mine", "cat")
        session.ensure(cfg, lambda m: None)
        names = [l.split(":")[1] for l in tmuxio.run("list-windows", "-t", "=room", "-F", "#{window_index}:#{window_name}")[1].splitlines()]
        self.assertEqual(sorted(names), ["agent-a", "agent-b", "hroom", "mine"])

    def test_tmux_defaults_applied(self):
        self.build()
        v = lambda *a: tmuxio.run("show-options", *a)[1]  # noqa: E731
        self.assertEqual(v("-v", "-t", "=room:", "mouse"), "on")
        self.assertEqual(v("-v", "-t", "=room:", "history-limit"), "50000")
        self.assertEqual(v("-sv", "escape-time"), "0")
        for w in ("hroom", "agent-a", "agent-b"):
            self.assertEqual(v("-wv", "-t", "=room:" + w, "mode-keys"), "vi")
            _, hist = tmuxio.run("display-message", "-p", "-t", "=room:" + w, "#{history_limit}")
            self.assertEqual(hist, "50000", w)      # window 0 too: options are set before any real pane exists
        rc, out = tmuxio.run("list-windows", "-t", "=room", "-F", "#{window_name}")
        self.assertNotIn("ouija-init", out)
        if session.clipboard_command():
            self.assertIn(session.clipboard_command().split()[0],
                          "\n".join(l for l in tmuxio.run("list-keys", "-T", "copy-mode-vi")[1].splitlines() if "MouseDragEnd1Pane" in l))

    def test_tmux_defaults_opt_out(self):
        self.build(tmux_defaults=False)
        self.assertNotEqual(tmuxio.run("show-options", "-v", "-t", "=room:", "mouse")[1], "on")   # session-local only
        self.assertEqual(tmuxio.run("show-options", "-v", "-t", "=room:", "history-limit")[1], "")
        self.assertNotEqual(tmuxio.run("show-options", "-wv", "-t", "=room:agent-a", "mode-keys")[1], "vi")
        self.assertTrue(all(r[3] for r in self.panes()))                 # identity is not part of the opt-out
        with self.assertRaises(config.ConfigError):
            config.validate(dict(make_config(os.environ["OUIJA_CONFIG"]), tmux_defaults="no"))


def diag_kind():
    from ouija import diag
    return diag.tmux_status("room").kind


if __name__ == "__main__":
    unittest.main()
