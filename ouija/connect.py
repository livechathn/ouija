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
from itertools import chain
from pathlib import Path
from typing import List, Optional, Tuple

from . import config as cfgmod, opencode
from .config import ConfigError, config_path

ROOT = Path(__file__).resolve().parent.parent
CLIENTS = ("claude", "codex", "opencode", "agy")
EXAMPLE = ROOT / "examples" / "agents.json"

# Canonical JSON hashes of previously shipped example configs. Ignore formatting,
# while preserving any user change to a field, an alias, or the window order.
STOCK_CONFIG_HASHES = {
    "36cff42ff55bd40dd752f871a43a514eaaecfdfc5ad124a4eac530ecd4d0a2a1",  # first release
    "91b1f656d2a8753eaec0c200e9bda88f4a489d90b693cf26ad7deea840e7ee9a",  # placeholder warnings
    "d52a68ec1bc72d03516e5cf75250c03c4693cbbe7d653570e941489f6d3a7218",  # five spirits, four shells
    "d9753324cc0ffdcdc216e4c5b1ab4c03f1f41e4e1e470cbaf6e1acce5ffdc65e",  # DAE1–DAE4
    "19bd59dc227beac31cc29947570fddb80d1e63cd41e900dc6fa08ecde1e9e894",  # window 0 + agent-1..agent-9, tmux_defaults
}


# ---------------------------------------------------------------- helpers
def client_exe(client: str) -> Optional[str]:
    found = shutil.which(client)
    if found is None and client == "opencode":
        fallback = Path.home() / ".opencode" / "bin" / client
        if fallback.is_file() and os.access(fallback, os.X_OK):
            return str(fallback)
    return found


def detect() -> List[str]:
    return [c for c in CLIENTS if client_exe(c)]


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
    if client == "agy":
        flags = ["--env", env[0]] if env else []
        command = [path, "mcp"]
        separator = ["--"] if any(arg.startswith("-") for arg in command) else []
        return ["agy", "mcp", "add", *flags, "ouija", *separator, *command]
    raise ValueError(f"unsupported client: {client}")


def remove_argv(client: str) -> List[str]:
    return [client, "mcp", "remove", "ouija"]


def snippet(client: str, path: str, me: str) -> str:
    if client == "opencode":
        return "Install OpenCode, then run `ouija connect --client opencode`."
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


def fingerprint(raw: str) -> str:
    canonical = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def auto_connect(path: Path, dry_run: bool) -> int:
    raw = path.read_text(encoding="utf-8")
    stamp = path.with_name(path.name + ".ouija-auto")
    digest = fingerprint(raw)
    managed = stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == digest
    example_raw = EXAMPLE.read_text(encoding="utf-8")
    if digest not in STOCK_CONFIG_HASHES and digest != fingerprint(example_raw) and not managed:
        print(f"kept your existing config at {path}; run `ouija` to start the room")
        return 0

    clients = detect()
    if not clients:
        print("ouija: no supported agent CLI found (claude, codex, opencode, agy).", file=sys.stderr)
        return 1

    example = json.loads(example_raw)
    data = json.loads(raw) if managed else json.loads(example_raw)
    agents = data["agents"]
    pending = [a for a in agents if cfgmod.is_placeholder(a["command"]) or not a["command"].strip()]
    existing = {Path(shlex.split(a["command"])[0]).name for a in agents if a not in pending}
    # Older managed configs kept only connected slots. Keep their assigned ids and order.
    ids = {a["id"] for a in agents}
    available = chain(pending, (a for a in example["agents"] if a["id"] not in ids))
    ready, failed = [], []
    executable = ouija_exe()
    for client in clients:
        if dry_run:
            print(f"dry run, would connect {client}")
            continue
        if (client == "opencode" or is_registered(client) is not True) and not register(client, executable, "", keep_existing=True):
            failed.append(client)
            continue
        if client not in existing:
            agent = next(available)
            agent["command"] = shlex.quote(client_exe(client))
            if agent["id"] not in ids:
                taken = {a["id"] for a in agents}
                taken.update(alias for entry in agents for alias in entry.get("aliases", []))
                agent["aliases"] = [alias for alias in agent["aliases"] if alias not in taken]
                agents.append(agent)
                ids.add(agent["id"])
        ready.append(client)

    if dry_run:
        return 0
    if ready and data != json.loads(raw):
        if path.read_text(encoding="utf-8") != raw:
            print(f"ouija: {path} changed during setup; kept your config", file=sys.stderr)
            return 1
        write_config(path, data)
        stamp.write_text(fingerprint(path.read_text(encoding="utf-8")) + "\n", encoding="utf-8")
    print("Ready: " + (", ".join(ready) or "none"))
    if failed:
        print("Failed: " + ", ".join(failed) + ". Run `ouija connect` to retry.", file=sys.stderr)
    if ready:
        print("Run `ouija` to start your room.")
    return int(bool(failed))


def register(client: str, executable: str, me: str, *, remove: bool = False, keep_existing: bool = False) -> bool:
    if client == "opencode":
        binary = client_exe(client)
        if binary is None:
            print("OpenCode is not installed", file=sys.stderr)
            return False
        try:
            rc, version = _run([binary, "--version"])
            if rc != 0:
                raise ConfigError("could not detect the OpenCode version")
            opencode.set_server(version, executable, me, remove=remove, keep_existing=keep_existing)
        except (ConfigError, OSError) as exc:
            print(f"OpenCode registration failed: {exc}", file=sys.stderr)
            return False
        action = "removed" if remove else "configured"
        print(f"{action} ouija in OpenCode {version.strip()} ({opencode.config_file()})")
        return True
    argv = remove_argv(client) if remove else add_argv(client, executable, me)
    rc, out = _run(argv)
    if rc != 0:
        print(f"registration failed ({shlex.join(argv)}):\n{out}", file=sys.stderr)
        return False
    if not remove and client == "agy" and is_registered(client) is not True:
        print("could not verify the ouija entry with `agy mcp list`", file=sys.stderr)
        return False
    action = "removed" if remove else "registered"
    print(f"{action} ouija in {client}" + (f" with OUIJA_ME={me}" if me else ""))
    return True


def run(args) -> int:
    if args.auto and (args.client or args.agent or args.as_ or args.remove):
        print("ouija: --auto cannot be combined with --client, --agent, or --as", file=sys.stderr)
        return 2
    if args.remove:
        if not args.client or args.agent or args.as_:
            print("ouija: --remove requires --client and changes only that MCP registration", file=sys.stderr)
            return 2
        if args.dry_run:
            print(f"dry run, would remove ouija from {args.client}")
            return 0
        return int(not register(args.client, ouija_exe(), "", remove=True))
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

    if args.auto or not (args.client or args.agent or args.as_):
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
    if not client_exe(client):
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
    # OpenCode replacements are a single atomic write to the global config.
    reg = None if client == "opencode" else is_registered(client)
    if reg:
        print(f"ouija is already registered in {client}.")
        skip_add = q.ask("Replace it or keep it? (replace/keep)", "replace").lower().startswith("k")
        if skip_add:
            print("kept the existing registration.")
        elif not args.dry_run and not register(client, exe, "", remove=True):
            return 1
    else:
        skip_add = False
    if not skip_add:
        if args.dry_run:
            print(f"dry run, would register ouija in {client}")
        elif not register(client, exe, me):
            return 1

    # 2. launch command in agents.json
    if agent_id:
        cmd = shlex.quote(client_exe(client))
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
