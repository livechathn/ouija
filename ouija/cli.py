"""`ouija` command line: up, chat, mcp, doctor, down, save, last, update."""
from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import sys
from pathlib import Path

from . import __version__, connect, session, tmuxio
from .config import Config, ConfigError, config_path, load, placeholder_agents, state_dir

ROOT = Path(__file__).resolve().parent.parent


def cmd_up(args) -> int:
    cfg = load()
    if not tmuxio.have_tmux():
        print("ouija: tmux not found on PATH. " + install_hint(False, True), file=sys.stderr)
        return 1
    for a in placeholder_agents(cfg):
        print(f"warning: agent '{a.id}' still has a placeholder launch command; "
              f"run `ouija connect` or edit {cfg.path}", flush=True)
    state = session.ensure(cfg)
    if state == "existing":
        print(f"session '{cfg.session}' is running")
    if args.no_attach:
        return 0
    exe = shutil.which("tmux")
    pre = ["-L", os.environ["OUIJA_SOCKET"]] if os.environ.get("OUIJA_SOCKET") else []
    sys.stdout.flush()
    if os.environ.get("TMUX"):
        os.execv(exe, ["tmux", *pre, "switch-client", "-t", "=" + cfg.session])
    os.execv(exe, ["tmux", *pre, "attach", "-t", "=" + cfg.session])


def cmd_down(args) -> int:
    cfg = load()
    if tmuxio.has_session(cfg.session):
        print(session.save(cfg))         # keep the last layout so a later `ouija` restores it
        session.clear_hooks(cfg)         # tearing the windows down must not overwrite that snapshot
    if args.forget:
        for p in (session.snap_path(), session._bak_path()):
            if p.exists():
                p.unlink()
        print("saved layout forgotten")
    rc, out = tmuxio.run("kill-session", "-t", "=" + cfg.session)
    print(f"session '{cfg.session}' stopped" if rc == 0 else f"session '{cfg.session}' is not running")
    return 0


def cmd_save(args) -> int:
    print(session.save(load()))
    return 0


def cmd_last(args) -> int:
    cfg = load()
    try:
        print(session.read_last(cfg, args.window, args.n), end="")
    except ValueError as e:
        print(f"ouija: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_connect(args) -> int:
    return connect.run(args)


def cmd_check(args) -> int:
    from . import bus
    cfg = load()
    if args.send_test and not os.environ.get("OUIJA_ME") and not os.environ.get("TMUX_PANE"):
        os.environ["OUIJA_ME"] = cfg.human          # run by the human from a plain terminal
    text, ok = bus.check_report(cfg)
    print(text)
    if args.send_test:
        print(f"\nsending a test message to '{args.send_test}' (you asked for this):")
        try:
            res = bus.tool_say({"to": args.send_test, "text": "ouija check: test message, you can ignore it."})
        except bus.OuijaError as e:
            print(f"FAILED: {e}")
            return 1
        print(res)
        ok = ok and res.startswith("Delivered")
    return 0 if ok else 1


def cmd_chat(args) -> int:
    from .chat import room
    return room()


def cmd_mcp(args) -> int:
    from .bus import serve
    serve()
    return 0


def install_hint(need_python: bool, need_tmux: bool) -> str:
    """Exact install command for this system. Printed only, never run."""
    pkgs = " ".join(p for p, n in (("python3", need_python), ("tmux", need_tmux)) if n)
    if not pkgs:
        return ""
    if shutil.which("brew"):
        return f"brew install {pkgs}"
    if shutil.which("dnf"):
        return f"sudo dnf install -y {pkgs}"
    if shutil.which("apt-get"):
        return f"sudo apt-get install -y {pkgs}"
    if platform.system() == "Darwin":
        return f"install Homebrew from https://brew.sh, then: brew install {pkgs}"
    return f"install {pkgs} with your system's package manager (no brew, dnf or apt-get found)"


def cmd_smoke(args) -> int:
    """Throwaway tmux server: build, deliver one message, save, kill the server, restore, compare, clean up."""
    import tempfile
    import time
    import uuid
    if not tmuxio.have_tmux():
        print("smoke: tmux not found. " + install_hint(False, True))
        return 1
    tmp = tempfile.mkdtemp(prefix="ouija-smoke-")
    sock = "ouija-smoke-" + uuid.uuid4().hex[:10]
    saved = dict(os.environ)
    failed = []

    def check(good: bool, label: str) -> None:
        print(f"[{'ok' if good else 'FAIL'}] smoke: {label}")
        if not good:
            failed.append(label)

    try:
        sub = os.path.join(tmp, "work")
        os.mkdir(sub)
        cfgp = os.path.join(tmp, "agents.json")
        with open(cfgp, "w") as f:
            json.dump({"session": "smoke", "human": "human", "agents": [
                {"id": "agent-a", "command": "cat"}, {"id": "agent-b", "command": "cat", "cwd": sub}]}, f)
        for k in ("TMUX", "TMUX_PANE", "OUIJA_SESSION"):
            os.environ.pop(k, None)
        os.environ.update(OUIJA_SOCKET=sock, OUIJA_CONFIG=cfgp, OUIJA_STATE=os.path.join(tmp, "state"),
                          OUIJA_ME="agent-a", OUIJA_CONFIRM_TIMEOUT="5")
        from . import bus
        cfg = load()
        quiet = lambda *_: None  # noqa: E731
        check(session.ensure(cfg, quiet) == "created", "session built from config")
        time.sleep(0.5)
        res = bus.tool_say({"to": "agent-b", "text": "smoke test"})
        check(res.startswith("Delivered"), res)
        before = session.capture(cfg)
        check(session.save(cfg).startswith("saved") or session.snap_path().exists(), "layout saved")
        tmuxio.run("kill-server")
        time.sleep(0.3)
        check(not tmuxio.has_session("smoke"), "tmux server killed (simulated crash)")
        check(session.ensure(load(), quiet) == "restored", "session restored from the saved layout")
        after = session.capture(cfg)
        same = lambda s: [(w["name"], [os.path.realpath(p["cwd"]) for p in w["panes"]]) for w in s["windows"]]  # noqa: E731
        check(bool(before and after) and same(before) == same(after), "window names, order and directories match")
        return 1 if failed else 0
    finally:
        tmuxio.run("kill-server")
        os.environ.clear()
        os.environ.update(saved)
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_doctor(args) -> int:
    if args.smoke:
        return cmd_smoke(args)
    ok = True

    def line(good: bool, label: str, detail: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"[{'ok' if good else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))

    v = sys.version_info
    print(f"[info] {platform.system()} {platform.machine()}, package manager: "
          + (next((m for m in ("brew", "dnf", "apt-get") if shutil.which(m)), "none of brew/dnf/apt-get")))
    line(v >= (3, 9), "python >= 3.9", f"{v.major}.{v.minor}.{v.micro} at {sys.executable}")
    t = shutil.which("tmux")
    rc, ver = tmuxio.run("-V") if t else (1, "not on PATH")
    line(bool(t) and rc == 0, "tmux", f"{ver} ({t})" if t else ver)
    if not t or v < (3, 9):
        print("       fix (run it yourself): " + install_hint(v < (3, 9), not t))
    p = config_path()
    cfg = None
    try:
        cfg = load()
        line(True, "config", f"{p} ({len(cfg.agents)} agents, session '{cfg.session}', human '{cfg.human}')")
    except ConfigError as e:
        line(False, "config", str(e))
    try:
        sd = state_dir()
        probe = sd / ".probe"
        probe.write_text("x")
        probe.unlink()
        line(True, "state dir writable", str(sd))
    except OSError as e:
        line(False, "state dir", str(e))
    if cfg and t:
        from . import diag
        st = diag.tmux_status(cfg.session)
        if st.ok:
            print(f"[info] session '{cfg.session}': running")
        elif st.kind == "denied":
            line(False, "tmux socket", diag.explain(st, cfg.session))
        else:
            print(f"[info] session '{cfg.session}': not running. " + diag.explain(st, cfg.session))
        for a in placeholder_agents(cfg):
            print(f"[warn] agent '{a.id}' still has a placeholder launch command (run `ouija connect`)")
    found = connect.detect()
    print("[info] agent CLIs on PATH: " + (", ".join(found) if found else "none found")
          + ("  -> `ouija connect` registers ouija in one of them" if found else ""))
    exe = shutil.which("ouija") or str(ROOT / "bin" / "ouija")
    print(f"""
MCP server command: {exe} mcp   (identity comes from OUIJA_ME or the tmux window)
Examples only; check each tool's own documentation, formats change.

Claude Code:
  claude mcp add ouija -- {exe} mcp

Antigravity CLI:
  agy mcp add ouija {exe} mcp

opencode (opencode.json):
  {{"mcp": {{"ouija": {{"type": "local", "command": ["{exe}", "mcp"], "enabled": true}}}}}}

codex (~/.codex/config.toml):
  [mcp_servers.ouija]
  command = "{exe}"
  args = ["mcp"]

Restart each agent once so it picks up the server.""")
    return 0 if ok else 1


DEFAULT_URL = "https://github.com/livechathn/ouija/archive/refs/heads/main.tar.gz"
MAX_TARBALL = 20 * 1024 * 1024


def _read_source(root: Path) -> dict:
    out = {}
    for line in (root / ".source").read_text().splitlines():
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip()
    return out


def _safe_extract(tgz: Path, into: Path) -> Path:
    """Extract a release tarball with one top-level directory; refuse absolute paths, '..' and links."""
    import tarfile
    with tarfile.open(tgz, "r:gz") as t:
        members = t.getmembers()
        tops = {m.name.split("/", 1)[0] for m in members if m.name}
        if len(tops) != 1:
            raise RuntimeError("the tarball must have exactly one top-level directory")
        for m in members:
            parts = Path(m.name).parts
            if m.name.startswith("/") or ".." in parts or not (m.isfile() or m.isdir()):
                raise RuntimeError(f"refusing tarball entry: {m.name}")
        t.extractall(into, members=members)
    return into / tops.pop()


def cmd_update(args) -> int:
    import hashlib
    import re
    import subprocess
    import tempfile
    import urllib.request
    dest = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "ouija"
    if not dest.exists() or dest.resolve() != ROOT.resolve():
        if not (ROOT / ".source").is_file():
            print(f"ouija: {ROOT} was not installed by install.sh (a git checkout?). Use `git pull` there instead.",
                  file=sys.stderr)
        else:
            print(f"ouija: running from {ROOT} but the installer would update {dest}; set XDG_DATA_HOME to match.",
                  file=sys.stderr)
        return 1
    # Installs made by the first release have no .source record: treat them as installed from the default URL.
    src = _read_source(ROOT) if (ROOT / ".source").is_file() else {}
    recorded = src.get("source", "")
    url = os.environ.get("OUIJA_URL") or (recorded if re.match(r"^(https|file)://", recorded) else DEFAULT_URL)
    with tempfile.TemporaryDirectory(prefix="ouija-update-") as tmp:
        tgz = Path(tmp, "ouija.tar.gz")
        try:
            with urllib.request.urlopen(url, timeout=60) as r, open(tgz, "wb") as f:
                got = 0
                while chunk := r.read(65536):
                    got += len(chunk)
                    if got > MAX_TARBALL:
                        raise RuntimeError("download is larger than expected; nothing changed")
                    f.write(chunk)
        except OSError as e:
            print(f"ouija: could not download {url}: {e}; nothing changed.", file=sys.stderr)
            return 1
        sha = hashlib.sha256(tgz.read_bytes()).hexdigest()
        if args.sha256 and sha != args.sha256.lower():
            print(f"ouija: SHA-256 mismatch (expected {args.sha256}, got {sha}); nothing changed.", file=sys.stderr)
            return 1
        tree = _safe_extract(tgz, Path(tmp, "src"))
        m = re.search(r'__version__ = "([^"]+)"', (tree / "ouija/__init__.py").read_text())
        new = m.group(1) if m else "?"
        if sha == src.get("sha256") and not args.force:
            print(f"ouija {__version__} is up to date ({url})")
            return 0
        if args.check:
            print(f"update available: {__version__} -> {new} ({url})")
            return 0
        if not (tree / "install.sh").is_file() or not (tree / "bin/ouija").is_file():
            raise RuntimeError("the download is not an ouija source tree; nothing changed")
        r = subprocess.run(["sh", str(tree / "install.sh"), "--from", str(tree)], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            print(r.stdout + r.stderr, file=sys.stderr)
            print("ouija: the installer failed; the previous version is still in place.", file=sys.stderr)
            return 1
        (dest / ".source").write_text(f"source={url}\nsha256={sha}\n")
    print(f"updated ouija {__version__} -> {new} from {url}")
    if not args.sha256:
        print("note: no --sha256 given, download not pinned to a known hash")
    print("running agents and the chat keep the old code until restarted (`ouija down` then `ouija`).")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ouija", description="A tmux room where CLI AI agents and a human message each other.")
    ap.add_argument("--version", action="version", version=f"ouija {__version__}")
    ap.add_argument("--config", help="path to agents.json (same as OUIJA_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", metavar="{up,connect,check,chat,mcp,doctor,down,save,last,update}")
    up = sub.add_parser("up", help="create (or attach to) the tmux session from the config")
    up.add_argument("--no-attach", action="store_true", help="create the session but do not attach")
    up.set_defaults(fn=cmd_up)
    sub.add_parser("chat", help="the human chat room (@mentions)").set_defaults(fn=cmd_chat)
    sub.add_parser("mcp", help="run the stdio MCP server").set_defaults(fn=cmd_mcp)
    dp = sub.add_parser("doctor", help="check the setup and print MCP config examples")
    dp.add_argument("--smoke", action="store_true", help="deliver one message on a throwaway tmux server, then clean up")
    dp.set_defaults(fn=cmd_doctor)
    dn = sub.add_parser("down", help="save the layout and stop the tmux session")
    dn.add_argument("--forget", action="store_true", help="also delete the saved layout")
    dn.set_defaults(fn=cmd_down)
    sub.add_parser("save", help="save the current layout now").set_defaults(fn=cmd_save)
    la = sub.add_parser("last", help="print the saved last lines of a window (needs last_lines in the config)")
    la.add_argument("window")
    la.add_argument("-n", type=int, default=0, help="only the last N lines")
    la.set_defaults(fn=cmd_last)
    cn = sub.add_parser("connect", help="register ouija as an MCP server in an agent CLI and set its launch command")
    cn.add_argument("--remove", action="store_true", help="remove the named client's MCP registration")
    cn.add_argument("--auto", action="store_true", help="connect all detected CLIs using an unedited example config")
    cn.add_argument("--client", choices=connect.CLIENTS)
    cn.add_argument("--as", dest="as_", metavar="AGENT_ID", help="pin OUIJA_ME for this registration (default: identity comes from the tmux window)")
    cn.add_argument("--agent", metavar="AGENT_ID", help="which agent window runs this client (default: same as --as, else asked)")
    cn.add_argument("--yes", "-y", action="store_true", help="accept defaults (replaces an existing ouija registration)")
    cn.add_argument("--dry-run", action="store_true", help="print what would run, change nothing")
    cn.set_defaults(fn=cmd_connect)
    ck = sub.add_parser("check", help="self-test: room, identity, are the windows alive")
    ck.add_argument("--send-test", metavar="AGENT", help="also send one test message to AGENT and report whether it arrived")
    ck.set_defaults(fn=cmd_check)
    upd = sub.add_parser("update", help="update this install from the public repo")
    upd.add_argument("--check", action="store_true", help="only say whether an update is available")
    upd.add_argument("--sha256", help="refuse the download unless it has this SHA-256")
    upd.add_argument("--force", action="store_true", help="reinstall even if already up to date")
    upd.set_defaults(fn=cmd_update)
    args = ap.parse_args(argv)
    if args.config:
        os.environ["OUIJA_CONFIG"] = args.config
    if not args.cmd:                      # bare `ouija` = up + attach (restoring the last layout if the session is gone)
        args.cmd, args.no_attach, args.fn = "up", False, cmd_up
    try:
        return args.fn(args)
    except ConfigError as e:
        print(f"ouija: {e}", file=sys.stderr)
        return 1
    except RuntimeError as e:
        print(f"ouija: {e}", file=sys.stderr)
        return 1
