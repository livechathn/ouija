"""Tell the reason tmux is unreachable, instead of one vague 'no session' message."""
from __future__ import annotations

from dataclasses import dataclass

from . import tmuxio

# kinds: ok | no_tmux | no_server | no_session | denied | error


@dataclass
class TmuxStatus:
    kind: str
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.kind == "ok"


def tmux_status(session: str) -> TmuxStatus:
    rc, out = tmuxio.run("has-session", "-t", "=" + session)
    if rc == 0:
        return TmuxStatus("ok")
    low = out.lower()
    if "operation not permitted" in low or "permission denied" in low:
        return TmuxStatus("denied", out)
    if rc == 127 and "not found" in low:
        return TmuxStatus("no_tmux", out)
    if "no server running" in low or ("error connecting" in low and "no such file" in low):
        return TmuxStatus("no_server", out)
    if "can't find session" in low or "no such session" in low:
        return TmuxStatus("no_session", out)
    return TmuxStatus("error", out)


def other_sessions() -> str:
    rc, out = tmuxio.run("list-sessions", "-F", "#{session_name}")
    return ", ".join(out.split()) if rc == 0 and out.strip() else ""


def explain(st: TmuxStatus, session: str) -> str:
    if st.kind == "no_tmux":
        return "tmux is not installed or not on this process's PATH (run `ouija doctor` in a normal terminal)."
    if st.kind == "no_server":
        return (f"No tmux server is running, so the room '{session}' is down. "
                "Start it from a normal terminal with `ouija`.")
    if st.kind == "no_session":
        others = other_sessions()
        return (f"tmux is running but has no session named '{session}'"
                + (f" (sessions present: {others})" if others else "")
                + ". Start the room with `ouija`, or check \"session\" in your agents.json.")
    if st.kind == "denied":
        return (f"tmux refused the connection ({st.detail}). This usually means the client running this process is "
                "sandboxed and cannot reach the tmux socket. Whether an MCP server registered in a client runs "
                "outside that client's sandbox depends on the client; that is client-specific and has not been "
                "verified by ouija for any client. Look for a client setting that allows access to the tmux socket "
                "directory (from a room window: `tmux display -p '#{socket_path}'`), or send from a window that is not "
                "sandboxed. Turning the whole sandbox off is not recommended just for this.")
    return f"tmux returned an error: {st.detail or 'unknown'}"


IDENTITY_UNKNOWN = ("I cannot tell who I am: this process is not running in a window of the room '{session}' and "
                    "OUIJA_ME is not set. Start the client from inside the room (`ouija`), or register ouija with an "
                    "explicit identity (`ouija connect --as <agent-id>`).")


def identity_problem(session: str) -> str:
    return IDENTITY_UNKNOWN.format(session=session)
