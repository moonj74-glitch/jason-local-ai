"""0.1.8: a question and its excerpts are stored in separate columns.

Before 0.1.8 they were saved as one text joined by a "[Supplied evidence]" marker line, so a marker
line inside the excerpts split the message in the wrong place on Regenerate and in the citation
check (Vibe's known minor item from the 0.1.6 review). Synthetic data only; fake llama.cpp.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from local_ai.citations import EVIDENCE_MARKER
from local_ai.storage import Store
from test_context_budget import FakeLlamaCpp
from test_workspace import Harness


TRICKY_EVIDENCE = ("Source: Notes.md (saved source #1)\nThe ferry left at dawn."
                   + EVIDENCE_MARKER +
                   "Source: Log.md (saved source #2)\n\"The harbour lamps were lit at nine o'clock\" by the keeper.")


class SeparateEvidenceTests(Harness, unittest.TestCase):
    def test_a_marker_line_inside_the_excerpts_no_longer_splits_the_message(self):
        FakeLlamaCpp.reply_text = 'It says "The harbour lamps were lit at nine o\'clock" (saved source #2).'
        result = self.chat("When were the lamps lit?", evidence=TRICKY_EVIDENCE)
        self.assertEqual(result["citation_check"]["status"], "ok", result["citation_check"])
        question = self.project()["messages"][0]
        self.assertEqual((question["prompt"], question["evidence"]), ("When were the lamps lit?", TRICKY_EVIDENCE))
        self.assertEqual(question["content"], "When were the lamps lit?" + EVIDENCE_MARKER + TRICKY_EVIDENCE,
                         "the chat view shows the same text as before")

        FakeLlamaCpp.reply_text = "Regenerated (saved source #2)."
        regenerated = self.post("/api/chat", {"project_code": "GENERAL", "regenerate": True})
        sent = FakeLlamaCpp.chats[-1]["messages"][-1]["content"]
        self.assertTrue(sent.startswith("When were the lamps lit?\n\n[Manually supplied source excerpts"), sent[:120])
        self.assertIn("The ferry left at dawn.", sent, "the whole excerpt is sent again, both parts")
        self.assertIn("The harbour lamps", sent)
        self.assertEqual(regenerated["citation_check"]["status"], "ok", regenerated["citation_check"])
        replies = [m for m in self.project()["messages"] if m["role"] == "assistant"]
        self.assertEqual(replies[-1]["citation_check"]["status"], "ok",
                         "the saved check uses the whole stored excerpt, both parts")

    def test_question_and_excerpt_are_stored_apart_and_exported(self):
        self.chat("  Plain question?  ", evidence="  An excerpt.  ")
        with self.store.connection() as db:
            row = dict(db.execute("SELECT content, evidence FROM messages WHERE role='user'").fetchone())
        self.assertEqual(row, {"content": "Plain question?", "evidence": "An excerpt."})
        exported = next(p for p in self.get("/api/export")["projects"] if p["code"] == "GENERAL")
        self.assertEqual((exported["messages"][0]["prompt"], exported["messages"][0]["evidence"]),
                         ("Plain question?", "An excerpt."))
        self.assertEqual(exported["conversations"][0]["title"], "Plain question?", "the chat is named from the question only")

    def test_a_question_without_excerpts_shows_as_before(self):
        self.chat("Just asking.")
        question = self.project()["messages"][0]
        self.assertEqual((question["content"], question["prompt"], question["evidence"]), ("Just asking.", "Just asking.", ""))
        self.chat("Follow-up.")
        history = [m["content"] for m in FakeLlamaCpp.chats[-1]["messages"][1:-1]]
        self.assertEqual(history, ["Just asking.", FakeLlamaCpp.reply_text])

    def test_older_messages_still_split_at_their_last_marker(self):
        conversation = self.store.create_conversation("GENERAL")["id"]
        self.store.save_exchange("GENERAL", "Older question" + EVIDENCE_MARKER + "Older excerpt (saved source #3)",
                                 "Older answer.", conversation)
        question = self.project()["messages"][0]
        self.assertEqual((question["prompt"], question["evidence"]), ("Older question", "Older excerpt (saved source #3)"))
        self.post("/api/chat", {"project_code": "GENERAL", "regenerate": True})
        sent = FakeLlamaCpp.chats[-1]["messages"][-1]["content"]
        self.assertIn("Older question", sent)
        self.assertIn("Older excerpt (saved source #3)", sent)


class UpgradeTests(unittest.TestCase):
    def test_a_0_1_7_database_gains_the_column_and_keeps_its_messages(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "local-ai.sqlite3"
            Store(path)
            db = sqlite3.connect(path)
            # Rebuild messages as 0.1.7 had it: no evidence column.
            db.executescript("""
                CREATE TABLE messages_old AS SELECT id, project_code, role, content, created_at, conversation_id, hidden
                FROM messages;
                DROP TABLE messages;
                ALTER TABLE messages_old RENAME TO messages;
            """)
            db.execute("INSERT INTO conversations(project_code,title,created_at) VALUES('GENERAL','Old','2026-11-21')")
            db.executemany("INSERT INTO messages(project_code,role,content,created_at,conversation_id,hidden) "
                           "VALUES('GENERAL',?,?,'2026-11-21',1,0)",
                           [("user", "Q" + EVIDENCE_MARKER + "E"), ("assistant", "A")])
            db.commit()
            db.close()
            store = Store(path)
            with store.connection() as check:
                columns = {row["name"] for row in check.execute("PRAGMA table_info(messages)")}
            self.assertIn("evidence", columns)
            messages = store.messages("GENERAL")
            self.assertEqual([(m["content"], m.get("prompt"), m.get("evidence")) for m in messages],
                             [("Q" + EVIDENCE_MARKER + "E", "Q", "E"), ("A", None, None)])


if __name__ == "__main__":
    unittest.main()
