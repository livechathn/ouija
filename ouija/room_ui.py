"""Full-screen terminal UI for the human room, using only the standard library."""
from __future__ import annotations

import codecs
import os
import queue
import re
import select
import sys
import termios
import threading
import tty
import unicodedata
from collections import deque
from dataclasses import dataclass
from typing import Optional

from . import chat, portraits

ESC = "\x1b["
RESET = ESC + "0m"
ENTER_SCREEN = ESC + "?1049h" + ESC + "?7l" + ESC + "?1000h" + ESC + "?1006h" + ESC + "?2004h"
LEAVE_SCREEN = ESC + "?2004l" + ESC + "?1006l" + ESC + "?1000l" + ESC + "?7h" + ESC + "?25h" + ESC + "?1049l"
PASTE_START, PASTE_END = ESC + "200~", ESC + "201~"
KEY = re.compile(r"\x1b(?:\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]|O[\x40-\x7e])")
WHEEL = re.compile(r"\x1b\[<(\d+);\d+;\d+M")
MAX_DRAFT = 6000


def cell_width(ch: str) -> int:
    if unicodedata.category(ch) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def width(text: str) -> int:
    return sum(map(cell_width, text))


def fit(text: str, columns: int) -> str:
    for i, ch in enumerate(text):
        columns -= cell_width(ch)
        if columns < 0:
            return text[:i]
    return text


def wrap(text: str, columns: int):
    for paragraph in text.split("\n"):
        while True:
            head = fit(paragraph, columns)
            if head == paragraph:
                yield head
                break
            cut = len(head) if paragraph[len(head)] == " " else head.rfind(" ")
            cut = cut if cut > 0 else max(1, len(head))
            # A two-cell glyph cannot fit inside a one-cell viewport.
            if not head:
                yield "…"
            else:
                yield paragraph[:cut]
            paragraph = paragraph[cut:].lstrip(" ")


@dataclass
class Entry:
    title: str
    text: str = ""
    color: Optional[int] = None


class Room:
    def __init__(self, cfg):
        self.cfg = cfg
        self.roster = {agent.id: portraits.for_agent(agent.id) for agent in cfg.agents}
        self.colors = {agent_id: portrait.accent for agent_id, portrait in self.roster.items()}
        self.color = "NO_COLOR" not in os.environ
        truecolor = os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")
        self.portrait_art = ({portrait: portraits.draw(portrait, truecolor) for portrait in set(self.roster.values())}
                             if self.color else {})
        self.state = {"traffic": True}
        self.incoming = queue.Queue()
        self.outgoing = queue.Queue()
        self.entries = deque(maxlen=500)
        self.history = deque(maxlen=200)
        self.history_index = None
        self.draft = ""
        self.text = ""
        self.cursor = 0
        self.input_start = 0
        self.pending = ""
        self.pasting = False
        self.done = False
        self.dirty = True
        self.offset = self.unread = 0
        self.columns, self.rows = 80, 24
        self.area_height = 19

    def paint(self, text, code):
        return f"{ESC}{code}m{text}{RESET}" if self.color else text

    def header(self, columns, available_rows):
        if available_rows < 2:
            return []
        prefix = fit(" OUIJA", columns)
        remaining = columns - width(prefix)
        tiles = [(fit(agent_id.upper(), 10), portrait) for agent_id, portrait in self.roster.items()]
        sizes = [max(portraits.PORTRAIT_WIDTH, width(name)) for name, _ in tiles]
        height = portraits.PORTRAIT_ROWS + 1
        shown = len(tiles)
        # Too narrow for everyone: draw the ones that fit and count the rest, but never fewer than four.
        while shown > min(4, len(tiles)) and sum(sizes[:shown]) + shown + 3 * (shown < len(tiles)) > columns:
            shown -= 1
        hidden = len(tiles) - shown
        art_width = sum(sizes[:shown]) + shown + 3 * bool(hidden)
        if self.color and self.portrait_art and available_rows >= height + 4 and art_width <= columns:
            lines = [""] * height
            if art_width <= remaining:          # the board joins them when there is room for it
                board = ("", prefix, " ☾  ☼ ", "", "  /\\  ", " /  \\ ", " \\__/ ", "  ·   ", "")
                lines = [self.paint(fit(line, width(prefix)) + " " * (width(prefix) - width(line)), "38;5;180")
                         for line in board]
            for (name, portrait), size in zip(tiles[:shown], sizes):
                parts = (*self.portrait_art[portrait], self.paint(name, f"1;38;5;{portrait.accent}"))
                part_widths = [portraits.PORTRAIT_WIDTH] * portraits.PORTRAIT_ROWS + [width(name)]
                for row, (part, part_width) in enumerate(zip(parts, part_widths)):
                    padding = size - part_width
                    lines[row] += " " * (1 + padding // 2) + part + " " * (padding - padding // 2)
            if hidden:
                lines = [line + "   " for line in lines[:-1]] + [lines[-1] + fit(f" +{hidden}", 3)]
            return lines
        # Compact faces preserve room for messages on small terminals and without color.
        compact = sum(width(name) + width(portrait.face) + 2 for name, portrait in tiles) > remaining
        for i, (name, portrait) in enumerate(tiles):
            face, color = portrait.face, portrait.accent
            tile = " " + (face[1:-1] if compact else face) + " " + name
            reserve = len(f" +{len(tiles) - i - 1}") if i < len(tiles) - 1 else 0
            if width(tile) + reserve > remaining:
                return [prefix + fit(f" +{len(tiles) - i}", remaining)]
            prefix += self.paint(tile, f"1;38;5;{color}")
            remaining -= width(tile)
        return [prefix]

    def render_entry(self, entry):
        if entry.color is None:
            return [self.paint(" " + line, "2") for line in wrap(entry.title, max(1, self.columns - 1))]
        color = f"38;5;{entry.color}"
        marker = self.paint("│", color)
        title = self.paint(fit("● " + entry.title, self.columns - 1), "1;" + color)
        lines = [" " + title]
        for line in wrap(entry.text, max(1, self.columns - 3)):
            lines.append(f" {marker} {line}" if self.columns >= 4 else fit(line, self.columns))
        return lines + [""]

    def add(self, entry, message=False):
        self.entries.append(entry)
        if self.offset:
            self.offset += len(self.render_entry(entry))
            self.unread += int(message)
        self.dirty = True

    def receive(self, frm, to, hour, text):
        if to == self.cfg.human:
            self.add(Entry(f"{frm} · {hour}", text, self.colors.get(frm, 250)), message=True)
        elif self.state["traffic"]:
            summary = text[:150].replace("\n", " ") + ("…" if len(text) > 150 else "")
            self.add(Entry(f"{hour} {frm} → {to}: {summary}"), message=True)

    def scroll(self, amount):
        self.offset = max(0, self.offset + amount)
        if not self.offset:
            self.unread = 0
        self.dirty = True

    def input_view(self, columns):
        self.input_start = min(self.input_start, self.cursor)
        cursor = width(self.text[self.input_start:self.cursor])
        while cursor >= columns:
            cursor -= cell_width(self.text[self.input_start])
            self.input_start += 1
        while self.input_start:
            previous = cell_width(self.text[self.input_start - 1])
            if cursor + previous >= columns:
                break
            cursor += previous
            self.input_start -= 1
        text = fit(self.text[self.input_start:], columns)
        return text, cursor

    def frame(self, columns, rows):
        self.columns, self.rows = columns, rows
        boxed = columns >= 12 and rows >= 5
        prefix = "│ you ▸ " if boxed else "▸ " if columns >= 4 else ""
        space = max(1, columns - width(prefix) - (2 if boxed else 0))
        text, cursor = self.input_view(space)
        input_line = self.paint(prefix, "1;38;5;45") + text
        bottom = rows - (4 if boxed else 1)
        header = self.header(columns, bottom)
        top = len(header)
        self.area_height = max(0, bottom - top)
        lines = [line for entry in self.entries for line in self.render_entry(entry)]
        self.offset = min(self.offset, max(0, len(lines) - self.area_height))
        end = len(lines) - self.offset
        visible = lines[max(0, end - self.area_height):end]
        visible = [""] * (self.area_height - len(visible)) + visible
        if self.offset and visible:
            count = f"↓ {self.unread} new"
            label = (count + " · " if self.unread else "↓ ") + "PgDn / wheel"
            visible[-1] = self.paint(fit(label, columns), "1;38;5;45")
        if not self.offset:
            self.unread = 0
        screen = header + visible
        if boxed:
            def edge(line):
                return self.paint(line, "38;5;30")
            screen += [edge("╭" + "─" * (columns - 2) + "╮"),
                       input_line + " " * (space - width(text) + 1) + edge("│"),
                       edge("╰" + "─" * (columns - 2) + "╯"),
                       self.paint(fit(" Enter send · ↑↓ history · PgUp/PgDn scroll · /help", columns), "2")]
        else:
            screen.append(input_line)
        input_row = bottom + (2 if boxed else 1)
        cursor_col = min(columns, width(prefix) + cursor + 1)
        return (ESC + "?25l" + "".join(f"{ESC}{i};1H{ESC}2K{line}{RESET}"
                                      for i, line in enumerate(screen, 1))
                + f"{ESC}{input_row};{cursor_col}H{ESC}?25h")

    def insert(self, text):
        text = chat.clean(text, multiline=True).replace("\n", " ")
        text = text[:MAX_DRAFT - len(self.text)]
        self.text = self.text[:self.cursor] + text + self.text[self.cursor:]
        self.cursor += len(text)

    def move_history(self, direction):
        if not self.history or (self.history_index is None and direction > 0):
            return
        if self.history_index is None:
            self.draft = self.text
            self.history_index = len(self.history)
        self.history_index = max(0, self.history_index + direction)
        if self.history_index == len(self.history):
            self.text, self.history_index = self.draft, None
        else:
            self.text = self.history[self.history_index]
        self.cursor, self.input_start = len(self.text), 0

    def submit(self):
        line = self.text.strip()
        self.text, self.cursor, self.input_start, self.history_index = "", 0, 0, None
        if not line:
            return
        if not self.history or self.history[-1] != line:
            self.history.append(line)
        self.scroll(-self.offset)
        if line in ("/quit", "/exit", "/q"):
            self.done = True
        elif line.startswith("/"):
            self.add(Entry(chat.command(self.cfg, self.state, line)))
        else:
            targets, message = chat.parse(self.cfg, line)
            if not targets or not message:
                self.add(Entry("Use @name or @all followed by a message. See /who."))
                return
            title = "you → " + " ".join("@" + target for target in targets)
            self.add(Entry(title, message, 45))
            self.outgoing.put((targets, message))

    def key(self, sequence):
        wheel = WHEEL.fullmatch(sequence)
        if wheel:
            button = int(wheel[1]) & ~28  # Ignore modifier bits in SGR mouse reporting.
            if button in (64, 65):
                self.scroll(3 if button == 64 else -3)
        elif sequence in (ESC + "A", "\x1bOA", ESC + "B", "\x1bOB"):
            self.move_history(-1 if sequence.endswith("A") else 1)
        elif sequence in (ESC + "C", "\x1bOC"):
            self.cursor = min(len(self.text), self.cursor + 1)
        elif sequence in (ESC + "D", "\x1bOD"):
            self.cursor = max(0, self.cursor - 1)
        elif sequence in (ESC + "H", "\x1bOH", ESC + "1~", ESC + "7~", "\x01"):
            self.cursor = 0
        elif sequence in (ESC + "F", "\x1bOF", ESC + "4~", ESC + "8~", "\x05"):
            self.cursor = len(self.text)
        elif sequence in (ESC + "5~", ESC + "6~"):
            page = max(1, self.area_height - 1)
            self.scroll(page if sequence == ESC + "5~" else -page)
        elif sequence in ("\r", "\n"):
            self.submit()
        elif sequence in ("\x7f", "\b") and self.cursor:
            self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
            self.cursor -= 1
        elif sequence in (ESC + "3~", "\x04"):
            if sequence == "\x04" and not self.text:
                self.done = True
            else:
                self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]
        elif sequence == "\x03":
            self.text, self.cursor, self.history_index = "", 0, None

    def feed(self, chunk):
        data = self.pending + chunk
        self.pending = ""
        while data and not self.done:
            if self.pasting:
                end = data.find(PASTE_END)
                if end >= 0:
                    self.insert(data[:end])
                    self.pasting, data = False, data[end + len(PASTE_END):]
                    continue
                # Keep a partial end marker for the next read.
                keep = max(i for i in range(len(PASTE_END)) if data.endswith(PASTE_END[:i]))
                self.insert(data[:len(data) - keep])
                self.pending = data[len(data) - keep:]
                break
            if data.startswith(PASTE_START):
                self.pasting, data = True, data[len(PASTE_START):]
            elif data.startswith("\x1b"):
                match = KEY.match(data)
                if match:
                    self.key(match[0])
                    data = data[match.end():]
                elif len(data) <= 64 and re.fullmatch(r"\x1b(?:\[[\x20-\x3f]*|O)?", data):
                    self.pending = data
                    break
                else:
                    data = data[1:]
            else:
                plain = re.match(r"[^\x00-\x1f\x7f]+", data)
                if plain:
                    self.insert(plain[0])
                    data = data[plain.end():]
                else:
                    self.key(data[0])
                    data = data[1:]
        self.dirty = True

    def deliver(self):
        for job in iter(self.outgoing.get, None):
            result = "  ".join(chat.send(self.cfg, *job))
            self.incoming.put(Entry(chat.clean(result, multiline=True)))

    def run(self):
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        stop = threading.Event()
        self.add(Entry(chat.help_text(self.cfg)))
        listener = threading.Thread(target=chat.listen, args=(
            self.cfg, lambda *message: self.incoming.put(message), stop), daemon=True)
        sender = threading.Thread(target=self.deliver)
        listener.start()
        sender.start()
        try:
            tty.setraw(fd)
            sys.stdout.write(ENTER_SCREEN)
            while not self.done:
                size = os.get_terminal_size(sys.stdout.fileno())
                while not self.incoming.empty():
                    item = self.incoming.get_nowait()
                    if isinstance(item, Entry):
                        self.add(item)
                    else:
                        self.receive(*item)
                dimensions = (size.columns or 80, size.lines or 24)
                if self.dirty or dimensions != (self.columns, self.rows):
                    sys.stdout.write(self.frame(*dimensions))
                    sys.stdout.flush()
                    self.dirty = False
                if select.select([fd], [], [], 0.1)[0]:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    self.feed(decoder.decode(chunk))
        finally:
            stop.set()
            self.outgoing.put(None)
            try:
                sys.stdout.write(LEAVE_SCREEN)
                sys.stdout.flush()
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        return 0
