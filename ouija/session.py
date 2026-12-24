"""Session lifecycle: build from config, snapshot the layout, restore it after a reboot or crash.

The snapshot (state dir, layout.json, mode 0600) records window names and order, the active window, the
pane split layout, and each pane's working directory. It never records typed text or scrollback, and restore
never replays any. Each window is restarted with the agent's `resume` command if set, else its `command`.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import tmuxio
from .config import WINDOW_RE, Config, state_dir

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

ROOT = Path(__file__).resolve().parent.parent
VERSION = 1
HOOKS = ("client-detached", "after-new-window", "after-split-window", "after-kill-pane", "window-renamed",
         "window-linked", "window-unlinked", "after-select-window", "pane-exited", "session-closed")
FORMAT = "\t".join(["#{window_index}", "#{window_name}", "#{window_active}", "#{window_layout}",
                    "#{pane_index}", "#{pane_current_path}"])


# ---------------------------------------------------------------- launching windows
def window_command(cfg: Config, me: str, command: str, pythonpath: bool = False) -> str:
    env = {"OUIJA_SESSION": cfg.session, "OUIJA_CONFIG": str(cfg.path)}
    if me:
        env["OUIJA_ME"] = me
    for k in ("OUIJA_STATE", "OUIJA_SOCKET"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if pythonpath:
        env["PYTHONPATH"] = str(ROOT)
    script = "export " + " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + "; "
    if command.strip():
        label = me or "window"
        script += f"{command}; rc=$?; echo; echo \"[{label}: command exited ($rc); this is a plain shell now]\"; "
    script += 'exec "${SHELL:-/bin/sh}"'
    return shlex.join(["sh", "-c", script])


def _config_items(cfg: Config) -> List[dict]:
    home = str(Path.home())
    chat = shlex.join([sys.executable, "-m", "ouija", "chat"])
    items = [{"name": cfg.human_window, "me": cfg.human, "cmd": chat, "py": True, "cwd": home, "splits": [], "layout": "",
              "index": 0}]
    for n, a in enumerate(cfg.agents, 1):
        items.append({"index": n, "name": a.window, "me": a.id, "cmd": a.command, "py": False,
                      "cwd": str(Path(a.cwd).expanduser()) if a.cwd else home, "splits": [], "layout": ""})
    for n, shell in enumerate(cfg.shells, len(items)):
        items.append({"index": n, "name": shell.window, "me": "", "cmd": "", "py": False,
                      "cwd": str(Path(shell.cwd).expanduser()) if shell.cwd else home, "splits": [], "layout": ""})
    return items


def _snapshot_items(cfg: Config, snap: dict, say: Callable[[str], None]) -> Tuple[List[dict], Optional[str]]:
    home = str(Path.home())
    chat = shlex.join([sys.executable, "-m", "ouija", "chat"])
    items, active = [], None
    for w in snap["windows"]:
        name = w["name"]
        cwds = []
        for pn in w["panes"]:
            c = pn["cwd"]
            if not (c and os.path.isdir(c)):
                say(f"  note: directory {c or '(unknown)'!r} for window '{name}' is gone; using home")
                c = home
            cwds.append(c)
        agent = cfg.agent_by_window(name)
        if name == cfg.human_window:
            it = {"me": cfg.human, "cmd": chat, "py": True}
        elif agent:
            it = {"me": agent.id, "cmd": agent.resume or agent.command, "py": False}
        else:
            it = {"me": "", "cmd": "", "py": False}              # a window the user made: plain shell
        it.update(name=name, cwd=cwds[0], splits=cwds[1:], layout=w.get("layout", ""))
        if isinstance(w.get("index"), int) and w["index"] >= 0:
            it["index"] = w["index"]
        items.append(it)
        if w.get("active"):
            active = name
    return items, active


HISTORY_LIMIT = "50000"
BORDER_FORMAT = " #{?@ouija_me,#{@ouija_me},#{pane_title}} "


def clipboard_command() -> Optional[str]:
    """The command that puts stdin on the system clipboard, or None (then mouse-copy is left alone)."""
    for exe, args in (("pbcopy", ""), ("wl-copy", ""), ("xclip", " -selection clipboard -i"), ("xsel", " --clipboard --input")):
        if shutil.which(exe):
            return exe + args
    return None


def _session_defaults(cfg: Config) -> None:
    """Session-scoped options applied before any real window exists, so history-limit reaches every pane."""
    t = "=" + cfg.session + ":"
    tmuxio.run("set-option", "-t", t, "history-limit", HISTORY_LIMIT)
    tmuxio.run("set-option", "-t", t, "mouse", "on")
    # these two are server-wide in tmux and cannot be scoped to one session
    tmuxio.run("set-option", "-s", "escape-time", "0")
    clip = clipboard_command()
    if clip:
        tmuxio.run("bind-key", "-T", "copy-mode-vi", "MouseDragEnd1Pane", "send-keys", "-X", "copy-pipe-and-cancel", clip)


def _window_options(cfg: Config, wid: str) -> None:
    """Per-window options for this session's windows only; pane borders always show who each pane is."""
    tmuxio.run("set-option", "-w", "-t", wid, "pane-border-status", "top")
    tmuxio.run("set-option", "-w", "-t", wid, "pane-border-format", BORDER_FORMAT)
    if cfg.tmux_defaults:
        tmuxio.run("set-option", "-w", "-t", wid, "mode-keys", "vi")


def _tag_pane(pane: str, me: str) -> None:
    if me:
        tmuxio.run("set-option", "-p", "-t", pane, "@ouija_me", me)


def _make(cfg: Config, items: List[dict], active: Optional[str], *, existing: bool = False) -> Dict[str, str]:
    """Create the session with explicit window indices (independent of the user's base-index).

    existing=True adds missing windows to a live session (repair): no placeholder, and a window whose index is
    taken by another window is appended instead."""
    ids: Dict[str, str] = {}
    sess = "=" + cfg.session
    tmp = None                                  # placeholder window, so session options exist before the real panes
    used: set = set()
    if existing:
        rc, out = tmuxio.run("list-windows", "-t", sess + ":", "-F", "#{window_index}")
        used = {int(x) for x in out.split() if x.isdigit()} if rc == 0 else set()
    if cfg.tmux_defaults and not existing:
        rc, out = tmuxio.run("new-session", "-d", "-s", cfg.session, "-n", "ouija-init", "-P", "-F",
                             "#{window_id} #{window_index}", "sleep 600")
        if rc != 0:
            raise RuntimeError(f"tmux failed creating session '{cfg.session}': {out}")
        tmp = out.strip().splitlines()[-1].split()
        _session_defaults(cfg)
    for i, it in enumerate(items):
        idx = it.get("index", i)
        cmd = window_command(cfg, it["me"], it["cmd"], it["py"])
        fmt = ["-P", "-F", "#{window_id} #{pane_id}"]
        if tmp is None and i == 0 and not existing:
            rc, out = tmuxio.run("new-session", "-d", "-s", cfg.session, "-n", it["name"], "-c", it["cwd"], *fmt, cmd)
            if rc == 0:
                wid = out.strip().splitlines()[-1].split()[0]
                tmuxio.run("move-window", "-s", wid, "-t", f"{sess}:{idx}")     # no-op if already there
        else:
            kill = ["-k"] if tmp and str(idx) == tmp[1] else []
            flags = ["-d"] if existing else []
            target = f"{sess}:" if existing and idx in used else f"{sess}:{idx}"
            rc, out = tmuxio.run("new-window", *flags, *kill, "-t", target, "-n", it["name"], "-c", it["cwd"], *fmt, cmd)
        if rc != 0:
            raise RuntimeError(f"tmux failed creating window '{it['name']}': {out}")
        wid, pane = out.strip().splitlines()[-1].split()[:2]
        ids[it["name"]] = wid
        if existing:
            used = {int(x) for x in tmuxio.run("list-windows", "-t", sess + ":", "-F", "#{window_index}")[1].split() if x.isdigit()}
        _window_options(cfg, wid)
        _tag_pane(pane, it["me"])
        for c in it["splits"]:
            rc, out = tmuxio.run("split-window", "-d", "-t", wid, "-c", c, "-P", "-F", "#{pane_id}",
                                 window_command(cfg, it["me"], "", False))
            if rc == 0 and out.strip():
                _tag_pane(out.strip().splitlines()[-1], it["me"])
        if it["splits"] and it["layout"]:
            tmuxio.run("select-layout", "-t", wid, it["layout"])
    if existing:                                # a placeholder left behind by an interrupted build
        rc, out = tmuxio.run("list-windows", "-t", sess + ":", "-F", "#{window_id}\t#{window_name}")
        for line in out.splitlines() if rc == 0 else ():
            wid_, _, name_ = line.partition("\t")
            if name_ == "ouija-init" and len(out.splitlines()) > 1:
                tmuxio.run("kill-window", "-t", wid_)
    elif tmp and tmuxio.run("list-windows", "-t", sess + ":", "-F", "#{window_id}")[1].split().count(tmp[0]):
        tmuxio.run("kill-window", "-t", tmp[0])
    target = ids.get(active or cfg.human_window)
    if target:
        tmuxio.run("select-window", "-t", target)
    return ids


# ---------------------------------------------------------------- snapshot
def snap_path() -> Path:
    return state_dir() / "layout.json"


def _bak_path() -> Path:
    return state_dir() / "layout.json.bak"


def capture(cfg: Config) -> Optional[dict]:
    rc, out = tmuxio.run("list-panes", "-s", "-t", "=" + cfg.session, "-F", FORMAT)
    if rc != 0:
        return None
    wins: Dict[int, dict] = {}
    active = ""
    for line in out.splitlines():
        idx, name, wact, layout, pidx, path = (line.split("\t") + [""] * 6)[:6]
        try:
            n = int(idx)
        except ValueError:
            continue
        w = wins.setdefault(n, {"name": name, "index": n, "layout": layout, "panes": []})
        w["panes"].append({"cwd": path})
        if wact == "1":
            active = name
    ordered = [wins[k] for k in sorted(wins)]
    for w in ordered:
        w["active"] = w["name"] == active
    return {"version": VERSION, "session": cfg.session, "windows": ordered}


def _same(a: Optional[dict], b: dict) -> bool:
    strip = lambda d: {k: v for k, v in d.items() if k != "saved_at"}  # noqa: E731
    return a is not None and strip(a) == strip(b)


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.chmod(str(tmp), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(str(tmp), str(path))


def _read(path: Path) -> Optional[dict]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def validate_snapshot(cfg: Config, d: object) -> Optional[str]:
    """None if usable, else the reason it is refused."""
    if not isinstance(d, dict) or d.get("version") != VERSION:
        return "unknown format"
    if d.get("session") != cfg.session:
        return f"it belongs to session {d.get('session')!r}, not {cfg.session!r}"
    wins = d.get("windows")
    if not isinstance(wins, list) or not wins:
        return "no windows"
    for w in wins:
        if not isinstance(w, dict) or not isinstance(w.get("name"), str) or not 0 < len(w["name"]) <= 64 \
                or re.search(r"[\x00-\x1f\x7f]", w["name"]):
            return "bad window entry"
        panes = w.get("panes")
        if not isinstance(panes, list) or not panes or not all(isinstance(p, dict) and isinstance(p.get("cwd", ""), str) for p in panes):
            return "bad pane entry"
        if not isinstance(w.get("layout", ""), str):
            return "bad layout"
    if not any(w["name"] == cfg.human_window for w in wins):
        return f"no human room window '{cfg.human_window}'"
    return None


@contextmanager
def _lock(name: str):
    if fcntl is None:
        yield
        return
    with (state_dir() / name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save(cfg: Config) -> str:
    """Write the live layout only when it includes the configured human room."""
    with _lock("layout.lock"):
        snap = capture(cfg)
        if not snap or not snap["windows"]:
            return "nothing to save (no live session); previous snapshot kept"
        reason = validate_snapshot(cfg, snap)
        if reason is not None:
            return f"nothing to save ({reason}); previous snapshot kept"
        snap["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        path = snap_path()
        old = _read(path)
        if _same(old, snap):
            return "layout unchanged"
        if validate_snapshot(cfg, old) is None:
            shutil.copyfile(str(path), str(_bak_path()))
            os.chmod(str(_bak_path()), 0o600)
        _write_private(path, json.dumps(snap, indent=1))
        if cfg.last_lines:
            save_tails(cfg, snap)
        return f"saved layout: {len(snap['windows'])} window(s)"


def _last_dir() -> Path:
    d = state_dir() / "last"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(str(d), 0o700)
    return d


def save_tails(cfg: Config, snap: dict) -> None:
    """Plain-text copy of the last N lines per window, for reading with `ouija last`. Never injected anywhere."""
    wins = tmuxio.list_windows(cfg.session) or {}
    for name, w in wins.items():
        if WINDOW_RE.match(name):
            rc, text = tmuxio.pane_text(w["pane"], cfg.last_lines)
            if rc == 0:
                _write_private(_last_dir() / (name + ".txt"), text + "\n")


def read_last(cfg: Config, window: str, n: int = 0) -> str:
    if not WINDOW_RE.match(window):
        raise ValueError(f"invalid window name {window!r}")
    try:
        text = (_last_dir() / (window + ".txt")).read_text(encoding="utf-8")
    except OSError:
        raise ValueError(f"no saved text for '{window}' (set \"last_lines\" in the config, then run `ouija save`)")
    return "\n".join(text.splitlines()[-n:]) if n else text


def load(cfg: Config) -> Tuple[Optional[dict], List[str]]:
    """(usable snapshot or None, notes to print). Tries layout.json then its .bak."""
    notes: List[str] = []
    for p in (snap_path(), _bak_path()):
        if not p.exists():
            continue
        d = _read(p)
        why = validate_snapshot(cfg, d) if d is not None else "unreadable or corrupt"
        if why is None:
            if p != snap_path():
                notes.append(f"using the previous snapshot ({p.name})")
            return d, notes
        notes.append(f"ignoring {p.name}: {why}")
    return None, notes


# ---------------------------------------------------------------- hooks
def hook_script(cfg: Config) -> Path:
    env = {"OUIJA_CONFIG": str(cfg.path), "OUIJA_STATE": str(state_dir()), "OUIJA_SESSION": cfg.session,
           "PYTHONPATH": str(ROOT)}
    if os.environ.get("OUIJA_SOCKET"):
        env["OUIJA_SOCKET"] = os.environ["OUIJA_SOCKET"]
    body = "#!/bin/sh\n" + "".join(f"export {k}={shlex.quote(v)}\n" for k, v in env.items())
    body += f"exec {shlex.quote(sys.executable)} -m ouija save >/dev/null 2>&1\n"
    p = state_dir() / "hook-save.sh"
    _write_private(p, body)
    os.chmod(str(p), 0o700)
    return p


def _session_id(cfg: Config) -> Optional[str]:
    """set-hook does not accept the exact-match '=name' form, so address the session by its id."""
    rc, out = tmuxio.run("list-sessions", "-F", "#{session_id}\t#{session_name}")
    for line in out.splitlines() if rc == 0 else ():
        sid, _, name = line.partition("\t")
        if name == cfg.session and sid.startswith("$"):
            return sid
    return None


def set_hooks(cfg: Config) -> None:
    p = str(hook_script(cfg))
    sid = _session_id(cfg)
    if "'" in p or not sid:
        return
    for h in HOOKS:
        tmuxio.run("set-hook", "-t", sid, h, f"run-shell -b '{p}'")


def clear_hooks(cfg: Config) -> None:
    sid = _session_id(cfg)
    for h in HOOKS if sid else ():
        tmuxio.run("set-hook", "-u", "-t", sid, h)


# ---------------------------------------------------------------- ensure
def ensure(cfg: Config, say: Callable[[str], None] = print) -> str:
    """Make sure the session is alive: 'existing', 'restored' or 'created'."""
    with _lock("session.lock"):
        return _ensure(cfg, say)


def _ensure(cfg: Config, say: Callable[[str], None]) -> str:
    if tmuxio.has_session(cfg.session):
        windows = tmuxio.list_windows(cfg.session)
        if windows is None:
            raise RuntimeError(f"could not read windows in tmux session '{cfg.session}'")
        missing = [item for item in _config_items(cfg) if item["name"] not in windows]
        if missing:
            added = _make(cfg, missing, None, existing=True)
            say(f"repaired session '{cfg.session}': added " + ", ".join(added))
        set_hooks(cfg)
        if missing:
            save(cfg)
        return "existing"
    snap, notes = load(cfg)
    for n in notes:
        say(f"ouija: {n}")
    if snap:
        items, active = _snapshot_items(cfg, snap, say)
        _make(cfg, items, active)
        names = [i["name"] for i in items]
        say(f"restored session '{cfg.session}' from the saved layout (saved {snap.get('saved_at', '?')}): "
            + ", ".join(names))
        for i in items:
            how = "resume" if (cfg.agent_by_window(i["name"]) and cfg.agent_by_window(i["name"]).resume) else "command"
            say(f"  {i['name']}: cwd {i['cwd']}" + (f", restarted with its {how}" if i["cmd"] and i["me"] != cfg.human else "")
                + (f", {1 + len(i['splits'])} panes" if i["splits"] else ""))
        missing = [a.id for a in cfg.agents if a.window not in names]
        if missing:
            say(f"  not in the snapshot (closed earlier?): {', '.join(missing)}; `ouija down --forget` then `ouija` rebuilds from config")
        result = "restored"
    else:
        _make(cfg, _config_items(cfg), None)
        say(f"created session '{cfg.session}' from the config with {len(cfg.agents)} agent window(s) and {len(cfg.shells)} plain shell(s)")
        result = "created"
    set_hooks(cfg)            # after the windows exist, so building them does not trigger partial saves
    save(cfg)
    return result
