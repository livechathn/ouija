"""`ouija connect`: register ouija as an MCP server in an agent CLI and set that agent's launch command.

Registration uses each CLI's own `mcp add` command (their flags were read from each CLI's --help, see README).
Only the entry named `ouija` is touched; nothing else in the client's settings.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from . import config as cfgmod
from .config import ConfigError, config_path

ROOT = Path(__file__).resolve().parent.parent
CLIENTS = ("claude", "codex", "opencode", "agy")
EXAMPLE = ROOT / "examples" / "agents.json"

# Canonical JSON hashes of the three shipped example configs. Ignore formatting,
# while preserving any user change to a field, an alias, or the window order.
STOCK_CONFIG_HASHES = {
    "36cff42ff55bd40dd752f871a43a514eaaecfdfc5ad124a4eac530ecd4d0a2a1",  # first release
    "91b1f656d2a8753eaec0c200e9bda88f4a489d90b693cf26ad7deea840e7ee9a",  # placeholder warnings
    "d9753324cc0ffdcdc216e4c5b1ab4c03f1f41e4e1e470cbaf6e1acce5ffdc65e",  # DAE1–DAE4
}


# ---------------------------------------------------------------- helpers
def detect() -> List[str]:
    return [c for c in CLIENTS if shutil.which(c)]


def ouija_exe() -> str:
    w = shutil.which("ouija")
    return os.path.abspath(w) if w else str(ROOT / "bin" / "ouija")


def _run(argv: List[str]) -> Tuple[int, str]:
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def is_registered(client: str) -> Optional[bool]:
    """True/False, or None if it could not be determined."""
    if client in ("claude", "codex"):
        rc, out = _run([client, "mcp", "get", "ouija"])
        return None if rc == 127 else rc == 0
    rc, out = _run([client, "mcp", "list"])
    if rc != 0:
        return None
    if client == "agy":
        return bool(re.search(r"(?m)^\s*ouija[ \t]", out))
    return bool(re.search(r"(?m)^\W*ouija\b", out))


def add_argv(client: str, path: str, me: str) -> List[str]:
    """The exact registration command for a supported client."""
    env = [f"OUIJA_ME={me}"] if me else []
    if client == "claude":
        return ["claude", "mcp", "add", "-s", "user", "ouija", *(["-e", env[0]] if env else []), "--", path, "mcp"]
    if client == "codex":
        return ["codex", "mcp", "add", "ouija", *(["--env", env[0]] if env else []), "--", path, "mcp"]
    if client == "opencode":
        return ["opencode", "mcp", "add", "--global", *(["--env", env[0]] if env else []), "ouija", "--", path, "mcp"]
    if client == "agy":
        flags = ["--env", env[0]] if env else []
        command = [path, "mcp"]
        separator = ["--"] if any(arg.startswith("-") for arg in command) else []
        return ["agy", "mcp", "add", *flags, "ouija", *separator, *command]
    raise ValueError(f"unsupported client: {client}")


def remove_argv(client: str) -> Optional[List[str]]:
    return None if client == "opencode" else [client, "mcp", "remove", "ouija"]


def snippet(client: str, path: str, me: str) -> str:
    return "Run: " + shlex.join(add_argv(client, path, me))


# ---------------------------------------------------------------- config edit
def update_agent_command(path: Path, agent_id: str, command: str) -> None:
    """Set one agent's launch command: keeps a .bak, writes atomically, touches nothing else."""
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    hit = [a for a in data.get("agents", []) if isinstance(a, dict) and str(a.get("id", "")).lower() == agent_id]
    if not hit:
        raise ConfigError(f"no agent '{agent_id}' in {path}")
    hit[0]["command"] = command
    write_config(path, data)


def write_config(path: Path, data: dict) -> None:
    cfgmod.validate(data, path)
    bak = path.with_name(path.name + ".bak")
    shutil.copyfile(str(path), str(bak))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(str(tmp), path.stat().st_mode & 0o777)
    except OSError:
        pass
    os.replace(str(tmp), str(path))


# ---------------------------------------------------------------- the flow
class Asker:
    def __init__(self, yes: bool):
        self.yes = yes

    def ask(self, prompt: str, default: str) -> str:
        if self.yes:
            return default
        try:
            ans = input(f"{prompt} [{default}] ").strip()
        except EOFError:
            return default
        return ans or default


PIN_NOTE = ("By default ouija learns who an agent is from the tmux window its client runs in, so ONE registration serves "
            "every window. Pinning OUIJA_ME fixes the identity of this registration instead: use it only if this client is "
            "run in a single window, or outside the room. If the same client runs in other windows they would all speak "
            "as the pinned agent.")


def auto_connect(path: Path, dry_run: bool) -> int:
    raw = path.read_text(encoding="utf-8")
    canonical = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode("utf-8")
    if hashlib.sha256(canonical).hexdigest() not in STOCK_CONFIG_HASHES:
        print(f"kept your existing config at {path}; run `ouija` to start the room")
        return 0

    clients = detect()
    if not clients:
        print("ouija: no supported agent CLI found on PATH (claude, codex, opencode, agy). "
              "Install one and run `ouija connect --auto` again.", file=sys.stderr)
        return 1

    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    data["agents"] = data["agents"][:len(clients)]
    path_to_ouija = ouija_exe()
    for client, agent in zip(clients, data["agents"]):
        agent["command"] = shlex.quote(shutil.which(client))
        if dry_run:
            print(f"dry run, would connect {agent['id']} to {client}")
            continue
        if is_registered(client) is not True and not register(client, path_to_ouija, ""):
            return 1
        print(f"{agent['id']} will run {client}")
    if dry_run:
        return 0
    if path.read_text(encoding="utf-8") != raw:
        print(f"ouija: {path} changed during setup; kept your config", file=sys.stderr)
        return 1
    write_config(path, data)
    print("Run `ouija` to start your room.")
    return 0


def register(client: str, executable: str, me: str) -> bool:
    argv = add_argv(client, executable, me)
    rc, out = _run(argv)
    if rc != 0:
        print(f"registration failed ({shlex.join(argv)}):\n{out}", file=sys.stderr)
        return False
    if client == "agy" and is_registered(client) is not True:
        print("could not verify the ouija entry with `agy mcp list`", file=sys.stderr)
        return False
    print(f"registered ouija in {client}" + (f" with OUIJA_ME={me}" if me else " (identity from the tmux window)"))
    return True


def run(args) -> int:
    if args.auto and (args.client or args.agent or args.as_):
        print("ouija: --auto cannot be combined with --client, --agent, or --as", file=sys.stderr)
        return 2
    q = Asker(args.yes)
    path = config_path()
    if not path.exists():                            # first run: start from the example config
        if not EXAMPLE.exists():
            print(f"ouija: no config at {path} and no example to copy", file=sys.stderr)
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(EXAMPLE), str(path))
        print(f"created {path} from the example config")
    try:
        cfg = cfgmod.load(path)
    except ConfigError as e:
        print(f"ouija: {e}", file=sys.stderr)
        return 1

    if args.auto:
        return auto_connect(path, args.dry_run)

    found = detect()
    client = args.client
    if not client:
        if not found:
            print("ouija: no agent CLI found on PATH (looked for: " + ", ".join(CLIENTS) + "). "
                  "Install one, or pass --client to get a snippet to paste.", file=sys.stderr)
            return 1
        print("agent CLIs found on PATH: " + ", ".join(found))
        client = q.ask("Which one?", found[0])
    if client not in CLIENTS:
        print(f"ouija: unknown client '{client}' (choose: {', '.join(CLIENTS)})", file=sys.stderr)
        return 2
    exe = ouija_exe()
    me = (args.as_ or "").lower()
    ids = [a.id for a in cfg.agents]
    if me and me not in ids + [cfg.human]:
        print(f"ouija: --as '{me}' is not an agent in {path} ({', '.join(ids)})", file=sys.stderr)
        return 2
    print(f"ouija executable: {exe}")
    if not shutil.which(client):
        print(f"{client} is not on PATH, so I cannot register it myself.\n" + snippet(client, exe, me))
        return 1

    # which agent window runs this client (for the launch command)
    agent_id = (args.agent or me or "").lower()
    if agent_id and agent_id not in ids:
        print(f"ouija: --agent '{agent_id}' is not an agent in {path} ({', '.join(ids)})", file=sys.stderr)
        return 2
    if not agent_id:
        pending = [a.id for a in cfg.agents if cfgmod.is_placeholder(a.command)] or ids
        agent_id = q.ask(f"Which agent window should run {client}? ({', '.join(ids)}; 'none' to skip)", pending[0]).lower()
        if agent_id == "none":
            agent_id = ""
        elif agent_id not in ids:
            print(f"ouija: '{agent_id}' is not an agent in {path}", file=sys.stderr)
            return 2
    if not me and not args.yes and agent_id:
        print(PIN_NOTE)
        if q.ask(f"Pin OUIJA_ME={agent_id} for this registration?", "n").lower().startswith("y"):
            me = agent_id

    # 1. registration
    reg = is_registered(client)
    skip_add = False
    if reg:
        print(f"ouija is already registered in {client}.")
        if q.ask("Replace it or keep it? (replace/keep)", "replace").lower().startswith("k"):
            skip_add = True
            print("kept the existing registration.")
        elif remove_argv(client) is None:
            print(f"{client} has no command to remove a server; edit its config to remove the old 'ouija' entry, "
                  "then run this again.")
            return 1
        elif not args.dry_run:
            rc, out = _run(remove_argv(client))
            if rc != 0:
                print(f"could not remove the old entry: {out}", file=sys.stderr)
                return 1
    elif reg is None:
        print(f"note: could not tell whether ouija is already registered in {client}; adding anyway.")
    if not skip_add:
        if args.dry_run:
            print("dry run, would run: " + shlex.join(add_argv(client, exe, me)))
        elif not register(client, exe, me):
            return 1

    # 2. launch command in agents.json
    if agent_id:
        cmd = shlex.quote(shutil.which(client))
        cur = next(a for a in cfg.agents if a.id == agent_id).command
        write = True
        if cur.strip() and not cfgmod.is_placeholder(cur) and cur != cmd:
            write = q.ask(f"{agent_id} already runs `{cur}`. Replace it with `{cmd}`?", "n").lower().startswith("y")
            if not write:
                print(f"left the command of '{agent_id}' as it was.")
        if write and cur != cmd:
            if args.dry_run:
                print(f"dry run, would set command of '{agent_id}' to {cmd} in {path}")
            else:
                update_agent_command(path, agent_id, cmd)
                print(f"set the launch command of '{agent_id}' to {cmd} in {path} (backup: {path.name}.bak)")

    print(f"""
Next:
  - A {client} that is ALREADY RUNNING must be restarted (or told to reload its MCP servers) before it sees ouija.
  - A new session does not inherit the old conversation: use {client}'s own resume/continue option if you need it
    (you can put it in the agent's "resume" field in the config).
  - Then run `ouija` to start the room, and `ouija check` to verify.""")
    return 0
