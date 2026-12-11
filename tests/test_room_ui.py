import re
import tempfile
import unittest
from pathlib import Path

from ouija import chat, config
from ouija.room_ui import Entry, Room, width

ROOT = Path(__file__).resolve().parent.parent


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.room = Room(config.load(ROOT / "examples/agents.json"))
        self.room.color = False

    def test_roster_and_input_fit_narrow_and_wide_terminals(self):
        room = self.room
        portrait = room.header(80, 20)
        self.assertEqual(len(portrait), 4)
        self.assertIn("╭─┴─╮", portrait[0])
        self.assertIn("├•‿•┤", portrait[1])
        self.assertIn("╱╞═╡╲", portrait[2])
        self.assertRegex(portrait[3], r"DAE1.*DAE2.*DAE3.*DAE4")
        narrow = room.header(30, 20)
        short = room.header(80, 5)
        self.assertEqual(len(narrow), 1)
        self.assertIn("+", narrow[0])
        self.assertEqual(len(short), 1)
        self.assertIn("[•‿•] DAE1", short[0])
        room.receive("dae1", room.cfg.human, "12:00", "漢" * 40)
        room.feed("@DAE1 looking good")
        for columns, rows in ((1, 1), (2, 4), (20, 7), (80, 24)):
            frame = room.frame(columns, rows)
            lines = re.findall(r"\x1b\[(\d+);1H\x1b\[2K([^\x1b]*)", frame)
            self.assertEqual([int(row) for row, _ in lines], list(range(1, rows + 1)))
            self.assertTrue(all(width(line) <= columns for _, line in lines))
        self.assertIn("│ you ▸ @DAE1 looking good", room.frame(80, 24))

    def test_eight_portraits_fit_standard_terminal(self):
        cfg = config.validate({"agents": [{"id": f"DAE{i}"} for i in range(1, 9)]})
        room = Room(cfg)
        room.color = False
        header = room.header(80, 20)
        self.assertEqual(len(header), 4)
        self.assertIn("DAE8", header[3])
        self.assertTrue(all(width(line) <= 80 for line in header))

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
