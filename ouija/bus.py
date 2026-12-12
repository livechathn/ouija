"""The message bus and the stdio MCP server (tools: who, say, inbox).

Standard library only. JSON-RPC over stdin/stdout, one JSON message per line.

Environment:
  OUIJA_ME       who I am (an agent id, or the human's name). Falls back to the tmux window.
  OUIJA_CONFIG   path to agents.json
  OUIJA_STATE    history/state directory
  OUIJA_CONFIRM_TIMEOUT  seconds to wait for delivery confirmation (default 6)
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import List, Optional

from . import __version__, diag, tmuxio
from .config import Config, ConfigError, load, state_dir

PROTOCOL_VERSION = "2024-11-05"
MAX_TEXT = 6000
HOP_WINDOW = 600          # s: a reply within this time of a received message gets hop+1


class OuijaError(Exception):
    pass


# ---------------------------------------------------------------- identity & text
def whoami(cfg: Config) -> str:
    return whoami_info(cfg)[0]


def whoami_info(cfg: Config) -> tuple:
    """(identity, source): OUIJA_ME, else the tmux window of this pane (if it belongs to our session), else 'unknown'."""
    me = os.environ.get("OUIJA_ME", "").strip().lower()
    if me:
        return me, "OUIJA_ME"
    pane = os.environ.get("TMUX_PANE", "").strip()
    if pane:
        rc, out = tmuxio.run("display-message", "-p", "-t", pane, "#{session_name}\t#{window_name}")
        ses, _, win = out.partition("\t")
        if rc == 0 and ses == cfg.session:
            if win == cfg.human_window:
                return cfg.human, f"tmux window '{win}'"
            agent = cfg.agent_by_window(win)
            if agent:
                return agent.id, f"tmux window '{win}'"
    return "unknown", "none"


def sanitize(text: object) -> str:
    """One line, no control characters (no stray keystrokes), length capped."""
    t = re.sub(r"[\x00-\x1f\x7f-\x9f  ]+", " ", str(text))
    return re.sub(r" {2,}", " ", t).strip()[:MAX_TEXT]


# ---------------------------------------------------------------- history & state
def _log_path():
    return state_dir() / "bus.jsonl"


def record(frm: str, to: str, hop: int, text: str) -> None:
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "from": frm, "to": to, "hop": hop, "text": text}
    with open(_log_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def history() -> List[dict]:
    try:
        lines = _log_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


def _state() -> dict:
    try:
        return json.loads((state_dir() / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def _save_state(st: dict) -> None:
    p = state_dir() / "state.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    os.replace(tmp, p)


def next_hop(who: str) -> int:
    r = _state().get("received", {}).get(who)
    if r and time.time() - r.get("t", 0) < HOP_WINDOW:
        return int(r.get("hop", 0)) + 1
    return 1


# ---------------------------------------------------------------- delivery
def confirm_delivery(pane: str, marker: str, wait: Optional[float] = None) -> bool:
    """Does the marker show up in the target pane? A busy TUI can swallow a paste even though tmux
    reports success; without this check the sender would be told 'delivered' when nothing arrived."""
    if wait is None:
        try:
            wait = float(os.environ.get("OUIJA_CONFIRM_TIMEOUT", "6"))
        except ValueError:
            wait = 6.0
    end = time.time() + wait
    while True:
        rc, out = tmuxio.pane_text(pane)
        if rc == 0 and marker in out:
            return True
        if time.time() >= end:
            return False
        time.sleep(0.25)


def deliver(cfg: Config, sender: str, target_id: str, text: str) -> str:
    """Paste into the target agent's window. Returns a human-readable result."""
    agent = cfg.resolve(target_id)[1]
    wins = tmuxio.list_windows(cfg.session)
    if wins is None:
        raise OuijaError("Could not deliver. " + diag.explain(diag.tmux_status(cfg.session), cfg.session))
    w = wins.get(agent.window)
    if w is None:
        return f"Could not deliver: no window '{agent.window}' in session '{cfg.session}'."
    if w["dead"]:
        return f"Could not deliver: the pane of {agent.id} is dead."
    hop = next_hop(sender)
    marker = f"[from {sender} | hop {hop}]"
    msg = f"{marker} {text}"
    rc, out = tmuxio.paste(w["pane"], msg)
    if rc != 0:
        return f"Could not deliver to {agent.id}: {out}"
    time.sleep(0.3 + len(msg) / 2500)          # let the TUI finish processing the paste before Enter
    tmuxio.run("send-keys", "-t", w["pane"], "Enter")
    record(sender, agent.id, hop, text)
    if not confirm_delivery(w["pane"], marker):
        return (f"SENT to {agent.id} (hop {hop}) but NOT seen in its pane after the timeout: it is probably busy "
                f"(a long turn, or a prompt waiting for input) and swallowed the paste. Check its window or resend later.")
    if agent.extra_enter:                       # some TUIs leave long pastes in the input box
        time.sleep(0.8)
        tmuxio.run("send-keys", "-t", w["pane"], "Enter")
    st = _state()
    st.setdefault("received", {})[agent.id] = {"hop": hop, "t": time.time()}
    _save_state(st)
    return f"Delivered to {agent.id} (hop {hop}), confirmed in its pane."


# ---------------------------------------------------------------- tools
def tool_who(args: dict) -> str:
    cfg = load()
    me = whoami(cfg)
    wins = tmuxio.list_windows(cfg.session)
    if wins is None:
        return (diag.explain(diag.tmux_status(cfg.session), cfg.session)
                + f" You can only leave messages for {cfg.human} (to=\"{cfg.human}\"). I am: {me}.")
    rows = [f"- {cfg.human} (human): messages appear in the '{cfg.human_window}' window"
            + (" (you)" if me == cfg.human else "")]
    for a in cfg.agents:
        w = wins.get(a.window)
        state = "missing window" if w is None else ("dead" if w["dead"] else "alive")
        extra = f" · {w['cmd']}" if w and w["cmd"] else ""
        rows.append(f"- {a.id}{' (you)' if a.id == me else ''}: {state}{extra}")
    note = ("\n" + diag.identity_problem(cfg.session)) if me == "unknown" else ""
    return f"In room '{cfg.session}' (I am {me}):\n" + "\n".join(rows) + note


def check_report(cfg: Config) -> tuple:
    """(text, ok): room, my identity and where it comes from, and whether each window is alive."""
    from .config import placeholder_agents
    me, how = whoami_info(cfg)
    st = diag.tmux_status(cfg.session)
    lines = [f"Room: {cfg.session}", f"Identity: {me} (from {how})"]
    ok = True
    if st.ok:
        lines.append("tmux: reachable, session found")
        wins = tmuxio.list_windows(cfg.session) or {}
        for a in cfg.agents:
            w = wins.get(a.window)
            lines.append(f"  {a.id}: " + ("missing window" if w is None else "dead" if w["dead"] else "alive"))
    else:
        ok = False
        lines.append("tmux: " + diag.explain(st, cfg.session))
    if me == "unknown":
        ok = False
        lines.append("identity: " + diag.identity_problem(cfg.session))
    for a in placeholder_agents(cfg):
        lines.append(f"warning: agent '{a.id}' still has a placeholder command (run `ouija connect`)")
    return "\n".join(lines), ok


def tool_check(args: dict) -> str:
    return check_report(load())[0]


def tool_say(args: dict) -> str:
    cfg = load()
    to = str(args.get("to", "")).strip().lower()
    text = sanitize(args.get("text", ""))
    if not text:
        raise OuijaError("missing text")
    hit = cfg.resolve(to)
    if hit is None:
        known = ", ".join([a.id for a in cfg.agents] + [cfg.human])
        raise OuijaError(f"unknown target '{to}'; valid targets: {known}")
    sender = whoami(cfg)
    if sender == "unknown":
        raise OuijaError(diag.identity_problem(cfg.session))
    kind, agent = hit
    target = cfg.human if kind == "human" else agent.id
    if target == sender:
        raise OuijaError("you cannot message yourself")
    if kind == "human":
        record(sender, cfg.human, next_hop(sender), text)
        return f"Left for {cfg.human} (shows up in the '{cfg.human_window}' window; nothing was typed into any pane)."
    return deliver(cfg, sender, target, text)


def tool_inbox(args: dict) -> str:
    try:
        n = max(1, min(200, int(args.get("n", 20))))
    except (TypeError, ValueError):
        n = 20
    me = whoami(load())
    mine = [m for m in history() if me in (m.get("from"), m.get("to"))][-n:]
    if not mine:
        return "Inbox empty."
    return "\n".join(f"{m['ts']} | {m['from']} -> {m['to']} | hop {m['hop']}: {m['text']}" for m in mine)


TOOLS = [
    {"name": "who",
     "description": "Who is in the room: the human and every configured agent window, alive or dead. Changes nothing.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "check",
     "description": "Self-test, read-only: the room, my identity (and where it comes from), whether tmux is reachable and "
                    "each window is alive, with the reason if not. Sends nothing.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "say",
     "description": ("Send a message to another agent: it is typed into that agent's tmux window as "
                     "'[from <me> | hop N] text'. Use the human's name to leave a message in the human's chat room "
                     f"(nothing is injected). One line, max {MAX_TEXT} characters. The result tells you if delivery was "
                     "confirmed; if it says NOT seen, the target was busy and may have swallowed it."),
     "inputSchema": {"type": "object", "properties": {
         "to": {"type": "string", "description": "agent id, alias, or the human's name"},
         "text": {"type": "string"}}, "required": ["to", "text"]}},
    {"name": "inbox",
     "description": "The last n messages (default 20) sent to me or by me.",
     "inputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}}},
]
HANDLERS = {"check": tool_check, "who": tool_who, "say": tool_say, "inbox": tool_inbox}


# ---------------------------------------------------------------- MCP stdio loop
def _reply(msg_id, result=None, error=None) -> None:
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        out["error"] = error
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg: dict) -> None:
    if "id" not in msg:
        return  # JSON-RPC notifications never get a reply.
    method, msg_id = msg.get("method"), msg["id"]
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        _reply(msg_id, {"protocolVersion": asked, "capabilities": {"tools": {}},
                        "serverInfo": {"name": "ouija", "version": __version__}})
    elif method == "tools/list":
        _reply(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        params = msg.get("params") or {}
        handler = HANDLERS.get(params.get("name"))
        if handler is None:
            _reply(msg_id, error={"code": -32601, "message": f"unknown tool: {params.get('name')}"})
            return
        try:
            text = handler(params.get("arguments") or {})
        except (OuijaError, ConfigError) as e:
            _reply(msg_id, {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True})
        except Exception as e:  # noqa: BLE001 - errors travel as text
            _reply(msg_id, {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True})
        else:
            _reply(msg_id, {"content": [{"type": "text", "text": text}]})
    elif method == "ping":
        _reply(msg_id, {})
    else:
        _reply(msg_id, error={"code": -32601, "message": f"method not supported: {method}"})


def serve() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            _reply(None, error={"code": -32600, "message": "invalid JSON-RPC request"})
            continue
        try:
            handle(msg)
        except Exception as e:  # noqa: BLE001
            if "id" in msg:
                _reply(msg["id"], error={"code": -32603, "message": str(e)})
