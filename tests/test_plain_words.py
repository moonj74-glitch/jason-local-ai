"""Small things Vibe noticed on 1 January 2027: a text file refused for no reason, and raw database words."""

import base64
import sqlite3
import unittest

from local_ai.documents import read_source
from test_streaming import StreamingHarness


def read(raw: bytes) -> str:
    return read_source("note.txt", base64.b64encode(raw).decode())


class TextFileTests(unittest.TestCase):
    TEXT = "The harbor \u201clights\u201d were lit \u2014 twice.\n\u00c9mile saw them."

    def test_utf_16_is_read_with_and_without_its_mark(self):
        for encoding in ("utf-16", "utf-16-le", "utf-16-be", "utf-8", "utf-8-sig"):
            with self.subTest(encoding):
                self.assertEqual(read(self.TEXT.encode(encoding)), self.TEXT)

    def test_tabs_and_page_breaks_are_text(self):
        self.assertEqual(read("one\ttwo\r\nthree\fnext page".encode("utf-16-le")), "one\ttwo\nthree\fnext page")

    def test_a_file_that_is_no_text_is_still_refused(self):
        for raw in (bytes(200), b"\x01\x00\x00\x00" * 60, b"MZ\x90\x00" + bytes(range(256)) * 2, b"good text\0here", b"\0" * 99,
                    b"\x01\x00" * 50, b"\x00\x02" * 50, bytes(b for c in range(1, 40) for b in (c, 0)), "text\x01".encode("utf-16-le")):
            with self.subTest(raw[:12]), self.assertRaises(ValueError):
                read(raw)


class SavingFailsTests(StreamingHarness, unittest.TestCase):
    def fail_with(self, words):
        def broken(*_args, **_kwargs):
            raise sqlite3.OperationalError(words)
        return broken

    def test_a_reply_that_cannot_be_saved_arrives_whole_and_says_why(self):
        self.store.save_exchange = self.fail_with("database or disk is full")
        _status, events = self.stream()
        self.assertEqual("".join(e["text"] for e in events[:-1]), "A synthetic reply.")
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("The disk is full. Make some room", events[-1]["error"])
        self.assertIn("database or disk is full", events[-1]["error"])

    def test_other_changes_say_it_too(self):
        for words, plain in (("database is locked", "Another program is using"), ("attempt to write a readonly database", "does not let this app"),
                             ("something new", "something new")):
            self.store.create_project = self.fail_with(words)
            status, answer = self.call("POST", "/api/projects", {"code": "NEW", "title": "New"})
            self.assertEqual(status, 500)
            self.assertIn(plain, answer["error"])


if __name__ == "__main__":
    unittest.main()
