"""The human's chat room: talk to agents with @mentions, see what they leave for you."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from typing import List, Tuple

from . import bus, session
from .config import Config, ConfigError, load, state_dir

try:
    import readline  # noqa: F401 - editable input line with history
except ImportError:  # pragma: no cover
    pass

MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9_-]+)")
COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def style(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def dim(t: str) -> str:
    return style("2", t)


def parse(cfg: Config, line: str) -> Tuple[List[str], str]:
    """(target agent ids, text). Text keeps the @mentions; it is empty if there is nothing but mentions."""
    targets: List[str] = []
    rest = line
    for m in MENTION.finditer(line):
        name = m.group(1).lower()
        if name == "all":
            targets = [a.id for a in cfg.agents]
            break
        hit = cfg.resolve(name)
        if hit and hit[0] == "agent" and hit[1].id not in targets:
            targets.append(hit[1].id)
    known = lambda m: m.group(1).lower() == "all" or bool(cfg.resolve(m.group(1)))  # noqa: E731
    rest = MENTION.sub(lambda m: "" if known(m) else m.group(0), line)
    text = re.sub(r"\s+", " ", line).strip() if re.search(r"\w", rest) else ""
    if "all" in {m.group(1).lower() for m in MENTION.finditer(line)}:
        text = "(to everyone) " + text if text else ""
    return targets, text


def help_text(cfg: Config) -> str:
    names = " ".join("@" + a.id for a in cfg.agents)
    return (f"{names} - to one or more agents - @all - to everyone - /who - /traffic (show or hide other messages) - "
            "/help - /quit. Detach from tmux with Ctrl-b d (everything keeps running).")


def listen(cfg: Config, state: dict) -> None:
    path = state_dir() / "bus.jsonl"
    try:
        pos = path.stat().st_size
    except OSError:
        pos = 0
    ticks = 0
    while True:
        time.sleep(0.5)
        ticks += 1
        if ticks % 120 == 0:              # also snapshot the layout every minute (directories change without hooks)
            try:
                session.save(cfg)
            except Exception:  # noqa: BLE001
                pass
        try:
            if path.stat().st_size <= pos:
                continue
            with open(path, encoding="utf-8") as f:
                f.seek(pos)
                new = f.read().splitlines()
                pos = f.tell()
        except OSError:
            continue
        for ln in new:
            try:
                m = json.loads(ln)
            except ValueError:
                continue
            frm, to, text = m.get("from", "?"), m.get("to", "?"), str(m.get("text", ""))
            if frm == cfg.human:
                continue
            hh = str(m.get("ts", ""))[11:16]
            if to == cfg.human:
                show(f"{dim(hh)} {style('1', frm)} > you: {text}")
            elif state["traffic"]:
                show(dim(f"{hh} {frm} > {to}: {text[:150]}{'...' if len(text) > 150 else ''}"))


def show(msg: str) -> None:
    """Print a line without clobbering what the human is typing."""
    try:
        import readline as rl
        buf = rl.get_line_buffer()
    except ImportError:
        buf = ""
    sys.stdout.write("\r\033[K" + msg + "\n> " + buf)
    sys.stdout.flush()


def send(cfg: Config, targets: List[str], text: str) -> List[str]:
    hint = f' (Reply to {cfg.human} with the ouija "say" tool, to="{cfg.human}".)'
    out = []
    for t in targets:
        try:
            r = bus.tool_say({"to": t, "text": text + hint})
            out.append(f"@{t} ok" if r.startswith("Delivered") else f"@{t} FAILED: {r}")
        except bus.OuijaError as e:
            out.append(f"@{t} FAILED: {e}")
    return out


def room() -> int:
    try:
        cfg = load()
    except ConfigError as e:
        print(f"ouija chat: {e}", file=sys.stderr)
        return 1
    os.environ["OUIJA_ME"] = cfg.human
    state = {"traffic": True}
    print(style("1", f"OUIJA room: {cfg.session}"), dim("- " + help_text(cfg)))
    print(dim(bus.tool_who({}).replace("\n", " ")))
    threading.Thread(target=listen, args=(cfg, state), daemon=True).start()
    while True:
        try:
            line = input("> ").strip()
        except KeyboardInterrupt:
            print(dim("\n(Ctrl-C only clears the line; /quit leaves the room)"))
            continue
        except EOFError:
            print()
            return 0
        if not line:
            continue
        if line in ("/quit", "/exit", "/q"):
            return 0
        if line == "/help":
            print(dim(help_text(cfg)))
        elif line == "/who":
            print(bus.tool_who({}))
        elif line == "/traffic":
            state["traffic"] = not state["traffic"]
            print(dim("other traffic: " + ("visible" if state["traffic"] else "hidden")))
        elif line.startswith("/"):
            print(dim("unknown command; try /help"))
        else:
            targets, text = parse(cfg, line)
            if not targets:
                print(dim("to whom? start with @name (see /who), or @all"))
            elif not text:
                print(dim("missing message after the @mention"))
            else:
                print("  " + "  ".join(send(cfg, targets, text)))
