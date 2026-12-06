"""Thin wrapper around the tmux binary found on PATH.

OUIJA_SOCKET (optional) selects a dedicated tmux server (`tmux -L <name>`); the tests use it
so they never touch real sessions.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Dict, Optional, Tuple


def have_tmux() -> bool:
    return shutil.which("tmux") is not None


def run(*args: str, input: Optional[str] = None, timeout: float = 8) -> Tuple[int, str]:
    exe = shutil.which("tmux")
    if not exe:
        return 127, "tmux not found on PATH"
    pre = ["-L", os.environ["OUIJA_SOCKET"]] if os.environ.get("OUIJA_SOCKET") else []
    try:
        r = subprocess.run([exe, *pre, *args], input=input, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def has_session(session: str) -> bool:
    return run("has-session", "-t", "=" + session)[0] == 0


def list_windows(session: str) -> Optional[Dict[str, dict]]:
    """window name -> {pane, dead, cmd} for the active pane of each window; None if no session."""
    rc, out = run("list-panes", "-s", "-t", "=" + session, "-F",
                  "#{window_name}\t#{pane_id}\t#{pane_dead}\t#{pane_active}\t#{pane_current_command}")
    if rc != 0:
        return None
    res: Dict[str, dict] = {}
    for line in out.splitlines():
        name, pane, dead, active, cmd = (line.split("\t") + [""] * 5)[:5]
        if active == "1":
            res[name] = {"pane": pane, "dead": dead == "1", "cmd": cmd}
    return res


def paste(pane: str, msg: str) -> Tuple[int, str]:
    """Deliver text in one go as a bracketed paste, not key by key, so long text stays one message."""
    buf = f"ouija-{os.getpid()}-{time.time_ns()}"
    rc, out = run("load-buffer", "-b", buf, "-", input=msg)
    if rc != 0:
        return rc, out
    rc, out = run("paste-buffer", "-p", "-d", "-b", buf, "-t", pane)
    if rc != 0:
        run("delete-buffer", "-b", buf)
    return rc, out


def pane_text(pane: str, lines: int = 120) -> Tuple[int, str]:
    return run("capture-pane", "-p", "-J", "-t", pane, "-S", f"-{lines}")
