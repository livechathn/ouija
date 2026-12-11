"""The human's chat room: talk to agents with @mentions, see what they leave for you."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import unicodedata
from typing import List, Tuple

from . import bus, session
from .config import Config, ConfigError, load, state_dir

MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9_-]+)")


def parse(cfg: Config, line: str) -> Tuple[List[str], str]:
    """(target agent ids, text). Text keeps the @mentions; it is empty if there is nothing but mentions."""
    targets: List[str] = []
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


def clean(text: str, multiline: bool = False) -> str:
    """Treat input and bus messages as text, never as terminal control sequences."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return "".join(ch for ch in text if (multiline and ch == "\n")
                   or unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))


class MessageLog:
    """Read complete UTF-8 records without losing a partially written final line."""

    def __init__(self, path):
        self.path = path
        self.file_id = None
        self.position = 0
        try:
            stat = path.stat()
            self.file_id = (stat.st_dev, stat.st_ino)
            self.position = stat.st_size
        except OSError:
            pass

    def read(self):
        messages = []
        try:
            with self.path.open("rb") as f:
                stat = os.fstat(f.fileno())
                file_id = (stat.st_dev, stat.st_ino)
                if file_id != self.file_id or stat.st_size < self.position:
                    self.file_id, self.position = file_id, 0
                f.seek(self.position)
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    self.position += len(line)
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(item, dict):
                        messages.append(item)
        except OSError:
            pass
        return messages


def listen(cfg: Config, receive, stop: threading.Event) -> None:
    path = state_dir() / "bus.jsonl"
    log = MessageLog(path)
    ticks = 0
    while not stop.wait(0.5):
        ticks += 1
        if ticks % 120 == 0:              # also snapshot the layout every minute (directories change without hooks)
            try:
                session.save(cfg)
            except Exception:  # noqa: BLE001
                pass
        for m in log.read():
            frm, to = clean(str(m.get("from", "?"))), clean(str(m.get("to", "?")))
            if frm == cfg.human:
                continue
            hour = clean(str(m.get("ts", ""))[11:16])
            receive(frm, to, hour, clean(str(m.get("text", "")), multiline=True))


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
    if sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb":
        from .room_ui import Room
        return Room(cfg).run()
    return line_room(cfg)


def line_room(cfg: Config) -> int:
    """Keep redirected input and simple terminals usable."""
    try:
        import readline  # noqa: F401
    except ImportError:  # pragma: no cover
        pass
    state = {"traffic": True}

    def receive(frm, to, hour, text):
        if to == cfg.human or state["traffic"]:
            print(f"{hour} {frm} > {to}: {text if to == cfg.human else text[:150]}", flush=True)

    stop = threading.Event()
    threading.Thread(target=listen, args=(cfg, receive, stop), daemon=True).start()
    try:
        return prompt(cfg, state)
    finally:
        stop.set()


def prompt(cfg: Config, state: dict) -> int:
    print(f"OUIJA room: {cfg.session} - {help_text(cfg)}")
    print(clean(bus.tool_who({}).replace("\n", " ")))
    while True:
        try:
            line = input("> ").strip()
        except KeyboardInterrupt:
            print("\n(Ctrl-C only clears the line; /quit leaves the room)")
            continue
        except EOFError:
            print()
            return 0
        if not line:
            continue
        if line in ("/quit", "/exit", "/q"):
            return 0
        if line.startswith("/"):
            print(command(cfg, state, line))
        else:
            targets, text = parse(cfg, line)
            if not targets:
                print("to whom? start with @name (see /who), or @all")
            elif not text:
                print("missing message after the @mention")
            else:
                print("  " + clean("  ".join(send(cfg, targets, text))))


def command(cfg: Config, state: dict, line: str) -> str:
    if line == "/help":
        return help_text(cfg)
    if line == "/who":
        return clean(bus.tool_who({}), multiline=True)
    if line == "/traffic":
        state["traffic"] = not state["traffic"]
        return "other traffic: " + ("visible" if state["traffic"] else "hidden")
    return "unknown command; try /help"
