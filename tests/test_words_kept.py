"""Vibe's four findings of 1 January 2027: words that changed, or answers that looked whole, without a word about it."""

from http.client import HTTPConnection
import json
import sqlite3
import unittest

from local_ai import storage
from local_ai.citations import check
from local_ai.server import backup_dir
from local_ai.storage import Store, _fingerprint
from test_context_budget import FakeLlamaCpp, words
from test_safe_restore import RestoreHarness
from test_streaming import StreamingHarness


class SealedBackupTests(RestoreHarness, unittest.TestCase):
    def change(self, old, new):
        """Changes bytes in the backup file itself, as a failing disk or a bad copy does."""
        raw = self.backup.read_bytes()
        self.assertIn(old, raw)
        self.assertEqual(len(old), len(new))
        self.backup.write_bytes(raw.replace(old, new))
        db = sqlite3.connect(self.backup)
        try:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok", "SQLite alone does not notice it")
        finally:
            db.close()

    def test_one_changed_letter_in_a_saved_reply_is_noticed(self):
        self.change(b"A synthetic reply.", b"A synthetiX reply.")
        self.assert_refused("no longer what was saved")
        listed = next(b for b in self.get("/api/backups")["backups"] if b["name"] == self.name)
        self.assertIn("damaged", listed["problem"])

    def test_one_changed_letter_in_a_saved_source_is_noticed(self):
        self.change(b"harbor lights", b"harbor nights")
        self.assert_refused("no longer what was saved")

    def test_an_untouched_backup_and_the_one_made_before_a_restore_both_work(self):
        self.restore()
        self.assertEqual(self.codes(), ["GENERAL", "KEEP"])
        self.restore(name=self.safety()[0].name)
        self.assertEqual(self.codes(), ["GENERAL", "KEEP", "LATER"])
        self.assertEqual(_fingerprint(self.store.path), self.before)

    def seals(self, path):
        db = sqlite3.connect(path)
        try:
            return db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='backup_seal'").fetchone()[0]
        finally:
            db.close()

    def test_data_in_use_never_carries_a_seal(self):
        self.assertEqual(self.seals(self.backup), 1)
        self.restore()
        self.assertEqual(self.seals(self.store.path), 0)
        with self.late():
            self.restore(400)
        self.assertEqual(self.seals(self.store.path), 0, "also after the earlier data was put back")
        copied = backup_dir(self.store) / "LAI BACKUP 2026-11-14 120000.sqlite3"
        storage._copy_database(self.backup, copied)       # a backup copied over the live file by hand, then used
        Store(copied).create_project("NEW", "New")
        self.assertEqual(Store.inspect_backup(copied)["projects"], 3)

    def test_a_good_backup_made_by_an_earlier_release_from_sealed_data_is_accepted(self):
        """Vibe's case: 0.1.10 restores a sealed backup, saves to it and backs it up, with the old seal still inside."""
        live = self.data / "old-release.sqlite3"
        storage._copy_database(self.backup, live)
        for script in ("INSERT INTO projects VALUES ('SINCE','Since','','2026-11-02')", "UPDATE projects SET instructions='Be kind'"):
            db = sqlite3.connect(live)
            db.execute(script)
            db.commit()
            db.close()
            self.backup.unlink()
            storage._copy_database(live, self.backup)
            self.assertEqual(self.seals(self.backup), 1)
            self.assertEqual(Store.inspect_backup(self.backup)["projects"], 3)
        live.unlink()
        self.restore()
        self.assertEqual(self.codes(), ["GENERAL", "KEEP", "SINCE"])

    def test_the_count_kept_with_a_seal_is_the_files_own(self):
        """Were it ever wrong, no damage would be noticed."""
        db = sqlite3.connect(self.backup)
        kept = db.execute("SELECT writes FROM backup_seal").fetchone()[0]
        db.close()
        self.assertEqual(kept, storage._writes(self.backup))

    def test_a_backup_from_before_seals_is_still_accepted(self):
        self.edit("")
        self.assertEqual(self.seals(self.backup), 0)
        self.restore()


class CutOffReplyTests(StreamingHarness, unittest.TestCase):
    def ask(self, stop_early=False, **body):
        """One streamed question; with stop_early, Stop is pressed after a few words. Returns the last event."""
        self.next_id += 1
        body = {"project_code": "GENERAL", "request_id": f"words-kept-{self.next_id}", **body}
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/api/chat/stream", body=json.dumps(body),
                           headers={"Content-Type": "application/json", "X-LAI-Token": self.token})
        response = connection.getresponse()
        if stop_early:
            self.events(response, limit=3)
            self.call("POST", "/api/chat/stop", {"request_id": body["request_id"]})
        done = self.events(response)[-1]
        connection.close()
        self.assertEqual((done["type"], done["stopped"]), ("done", stop_early))
        return done

    def exported(self):
        projects = self.call("GET", "/api/export")[1]["projects"]
        return next(p for p in projects if p["code"] == "GENERAL")["messages"]

    def test_a_stopped_reply_still_says_so_later(self):
        FakeLlamaCpp.reply_text, FakeLlamaCpp.chunk_delay = words(60), 0.05
        self.ask(stop_early=True, prompt="One")
        self.assertEqual([m["cut_off"] for m in self.saved()], [None, "stopped"])

    def test_a_whole_reply_is_not_marked_and_one_at_the_length_limit_is(self):
        self.ask(prompt="One")
        FakeLlamaCpp.finish_reason = "length"
        self.ask(prompt="Two")
        self.assertEqual([m["cut_off"] for m in self.saved()], [None, None, None, "length"])

    def test_stopping_a_new_try_leaves_the_earlier_answer_in_the_chat(self):
        FakeLlamaCpp.reply_text = "The whole first answer."
        conversation = self.ask(prompt="When?")["conversation_id"]
        FakeLlamaCpp.reply_text, FakeLlamaCpp.chunk_delay = words(60), 0.05
        self.ask(stop_early=True, conversation_id=conversation, regenerate=True)
        self.assertEqual([m["content"] for m in self.saved()], ["When?", "The whole first answer."])
        kept = self.exported()[-1]
        self.assertEqual((kept["hidden"], kept["cut_off"], kept["content"][:4]), (1, "stopped", "word"), "nothing is thrown away")
        FakeLlamaCpp.reply_text, FakeLlamaCpp.chunk_delay = "A whole second answer.", 0
        self.ask(conversation_id=conversation, regenerate=True)
        self.assertEqual([m["content"] for m in self.saved()], ["When?", "A whole second answer."])


class ShortQuoteTests(unittest.TestCase):
    EVIDENCE = "The valve is safe and sound. Do use it every day."

    def test_a_short_made_up_quote_is_reported(self):
        for quote in ("is unsafe", "do not use"):
            result = check(f'The manual says "{quote}" about the valve.', self.EVIDENCE)
            self.assertEqual((result["status"], result["quotes"]), ("warning", [{"text": quote, "found": False}]))

    def test_a_short_true_quote_is_found_and_one_word_is_left_alone(self):
        self.assertEqual(check('It is "safe and sound" and "every day" works.', self.EVIDENCE)["status"], "ok")
        self.assertEqual(check('The "old" valve.', self.EVIDENCE)["status"], "none")

    def test_without_excerpts_a_short_phrase_gives_no_note(self):
        self.assertEqual(check('Say "good morning" first.', "")["status"], "none")


if __name__ == "__main__":
    unittest.main()
