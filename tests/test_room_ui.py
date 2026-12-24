import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ouija import chat, config, portraits
from ouija.room_ui import Entry, Room, width

ROOT = Path(__file__).resolve().parent.parent


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.room = Room(config.validate({"human": "human", "agents": [
            {"id": f"DAE{i}", "aliases": ["a"] if i == 1 else []} for i in range(1, 5)]}))
        self.room.color = False

    def test_roster_and_input_fit_narrow_and_wide_terminals(self):
        room = self.room
        self.assertEqual(len(room.header(80, 20)), 1)
        narrow = room.header(30, 20)
        short = room.header(80, 5)
        self.assertEqual(len(narrow), 1)
        self.assertIn("+", narrow[0])
        self.assertEqual(len(short), 1)
        self.assertIn("‹·› DAE1", short[0])
        room.receive("dae1", room.cfg.human, "12:00", "漢" * 40)
        room.feed("@DAE1 looking good")
        for columns, rows in ((1, 1), (2, 4), (20, 7), (80, 24)):
            frame = room.frame(columns, rows)
            lines = re.findall(r"\x1b\[(\d+);1H\x1b\[2K([^\x1b]*)", frame)
            self.assertEqual([int(row) for row, _ in lines], list(range(1, rows + 1)))
            self.assertTrue(all(width(line) <= columns for _, line in lines))
        self.assertIn("│ you ▸ @DAE1 looking good", room.frame(80, 24))

    def test_pixel_portraits_fit_standard_and_wide_terminals(self):
        cfg = config.load(ROOT / "examples" / "agents.json")
        with patch.dict(os.environ, {}, clear=True):
            room = Room(cfg)
        header = room.header(80, 20)
        self.assertEqual(len(header), 9)
        self.assertRegex(header[-1], r"DAMON.*TURING.*FEYNMAN.*ADA.*MEDUSA.*\+2")
        self.assertNotIn("SHELL", "".join(header))
        self.assertTrue(any("▀" in row for row in header))
        self.assertTrue(any("▄" in row for row in header))
        self.assertIn("\x1b[38;5;", "".join(header))
        self.assertIn(";48;5;", "".join(header))
        for line in header:
            self.assertLessEqual(width(re.sub(r"\x1b\[[0-9;]+m", "", line)), 80)
        self.assertNotIn("OUIJA", "".join(header))
        self.assertRegex(room.header(105, 20)[-1], r"MEDUSA.*LILITH.*IZEVEL")
        self.assertNotIn("+", re.sub(r"\x1b\[[0-9;]*m", "", room.header(105, 20)[-1]))
        wide = room.header(111, 20)
        self.assertIn("OUIJA", "".join(wide))
        for lines, columns in ((header, 80), (room.header(104, 20), 104), (wide, 111)):
            sizes = {width(re.sub(r"\x1b\[[0-9;]*m", "", line)) for line in lines}
            self.assertEqual(len(sizes), 1)
            self.assertLessEqual(sizes.pop(), columns)
        self.assertEqual(len(room.header(62, 20)), 1)
        self.assertEqual(len(room.header(80, 12)), 1)

    def test_portraits_follow_agent_ids_and_preserve_custom_ids(self):
        cfg = config.validate({"agents": [{"id": name} for name in ("guest", "medusa", "damon")]})
        with patch.dict(os.environ, {}, clear=True):
            room = Room(cfg)
        self.assertIs(room.roster["guest"], portraits.FALLBACK)
        self.assertIs(room.roster["medusa"], portraits.SPIRITS["medusa"])
        self.assertIs(room.roster["damon"], portraits.SPIRITS["damon"])
        self.assertRegex(room.header(80, 20)[-1], r"GUEST.*MEDUSA.*DAMON")

    def test_truecolor_and_no_color_rosters(self):
        with patch.dict(os.environ, {"COLORTERM": "truecolor"}, clear=True):
            header = Room(self.room.cfg).header(80, 20)
        self.assertIn("\x1b[38;2;", "".join(header))
        self.assertIn(";48;2;", "".join(header))
        with patch.dict(os.environ, {"COLORTERM": "24bit", "NO_COLOR": ""}, clear=True):
            header = Room(self.room.cfg).header(80, 20)
        self.assertEqual(len(header), 1)
        self.assertIn("‹·› DAE1", header[0])
        self.assertNotIn("\x1b", header[0])

    def test_pixel_art_has_distinct_silhouettes_and_palettes(self):
        sprites = [*portraits.SPIRITS.values(), portraits.FALLBACK]
        silhouettes = {tuple(re.sub(r"[0-9a-f]{6}", "######", row) for row in sprite.pixels) for sprite in sprites}
        self.assertEqual(len(silhouettes), len(sprites))
        self.assertEqual(len({sprite.accent for sprite in sprites}), len(sprites))
        for sprite in sprites:
            self.assertEqual(len(sprite.pixels), 16)
            for row in sprite.pixels:
                self.assertRegex(row, r"^([0-9a-f]{6}|\.{6}){14}$")

    def test_xterm_colors_keep_exact_matches_and_neutral_grays(self):
        for index in (16, 21, 111, 196, 231, 244):
            self.assertEqual(portraits.nearest_xterm(portraits.XTERM_COLORS[index - 16]), index)
        r, g, b = portraits.XTERM_COLORS[portraits.nearest_xterm((90, 90, 92)) - 16]
        self.assertTrue(r == g == b)

    def test_scroll_preserves_position_and_reports_new_messages(self):
        room = self.room
        room.frame(80, 12)
        for x in range(25):
            room.add(Entry(f"past message {x}"))
        room.feed("\x1b[5~")
        self.assertGreater(room.offset, 0)
        previous = room.offset
        room.receive("dae1", room.cfg.human, "12:00", "new message")
        self.assertGreater(room.offset, previous)
        frame = room.frame(80, 12)
        self.assertIn("↓ 1 new", frame)
        self.assertNotIn("new message", frame)
        offset = room.offset
        room.feed("\x1b[<65;10;4M")
        self.assertEqual(room.offset, offset - 3)
        room.feed("\x1b[6~" * 4)
        self.assertIn("new message", room.frame(80, 12))
        self.assertEqual(room.unread, 0)

    def test_fragmented_paste_never_submits_embedded_newlines(self):
        room = self.room
        for fragment in ("\x1b[20", "0~@DAE1 first\r\nsecond\x1b[2", "0", "1~"):
            room.feed(fragment)
        self.assertEqual(room.text, "@DAE1 first second")
        self.assertTrue(room.outgoing.empty())
        room.feed("\r")
        self.assertEqual(room.outgoing.get_nowait(), (["dae1"], "@DAE1 first second"))
        self.assertIn("you → @dae1", room.frame(80, 24))

    def test_history_restores_draft_and_cursor_can_edit(self):
        room = self.room
        room.feed("@DAE1 first\r@DAE2 second\rdraft")
        room.feed("\x1b[")
        room.feed("A\x1b[A")
        self.assertEqual(room.text, "@DAE1 first")
        room.feed("\x1b[B\x1b[B\x1b[D\x7f")
        self.assertEqual(room.text, "drat")

    def test_reader_keeps_partial_records_and_handles_replaced_log(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "bus.jsonl")
            path.write_bytes(b'{"old":true}\n')
            log = chat.MessageLog(path)
            with path.open("ab") as writer:
                writer.write(b'{"text":"caf\xc3')
            self.assertEqual(log.read(), [])
            with path.open("ab") as writer:
                writer.write(b'\xa9"}\nfalse\n?\n')
            self.assertEqual(log.read(), [{"text": "café"}])
            path.rename(path.with_suffix(".old"))
            path.write_bytes(b'{"new":true}\n')
            self.assertEqual(log.read(), [{"new": True}])

    def test_terminal_controls_are_removed_from_message_text(self):
        result = chat.clean("hello\x1b[31m\r\nnext\x07\u009b", multiline=True)
        self.assertEqual(result, "hello[31m\nnext")
