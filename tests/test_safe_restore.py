"""Restoring a backup: what is refused, what is put back, and what is said when that fails.

Real modules and real SQLite files with made-up data. No model, no real data folder."""

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import unittest
from unittest import mock

from local_ai import storage
from local_ai.server import backup_dir
from local_ai.storage import RestoreFailed, Store, _fingerprint
from test_context_budget import FakeLlamaCpp, words
from test_workspace import Harness

REPO = Path(__file__).resolve().parents[1]
NAME = "LAI BACKUP 2026-11-13 120000.sqlite3"
FIRST = """
    CREATE TABLE projects (code TEXT PRIMARY KEY, title TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
    CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code),
                         status TEXT NOT NULL CHECK(status IN ('accepted','held','proposed','superseded')),
                         body TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
    CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code),
                           role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL, created_at TEXT NOT NULL);
    INSERT INTO projects VALUES ('GENERAL','General','','2026-11-01'), ('OLD','Old','Be kind','2026-11-01');
    INSERT INTO ledger(project_code,status,body,source,created_at) VALUES ('OLD','held','Old hold','Jason','2026-11-01');
    INSERT INTO messages(project_code,role,content,created_at) VALUES ('OLD','user','Old Q','2026-11-01'), ('OLD','assistant','Old A','2026-11-01');
"""
WITH_SOURCES = FIRST + """
    CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code), name TEXT NOT NULL,
                          body TEXT NOT NULL, text_digest TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(project_code, name, text_digest));
    INSERT INTO sources(project_code,name,body,text_digest,created_at) VALUES ('OLD','N.md','Old harbor notes','x','2026-11-02');
"""


class Killed(BaseException):
    """Stands in for the app being closed: nothing in the app catches it."""


class RestoreHarness(Harness):
    def setUp(self):
        super().setUp()
        self.post("/api/projects", {"code": "KEEP", "title": "Keep me"})
        entry = self.post("/api/ledger", {"project_code": "KEEP", "status": "held", "body": "First", "source": "Jason"})
        self.post("/api/ledger/update", {"project_code": "KEEP", "id": entry["id"], "status": "held", "body": "Second", "reference": "Jason"})
        self.chat("A question", code="KEEP", evidence="An excerpt")
        self.store.add_source("KEEP", "N.md", "harbor lights")
        self.name = self.post("/api/backups/create", {})["created"]
        self.backup = backup_dir(self.store) / self.name
        self.post("/api/projects", {"code": "LATER", "title": "Added later"})
        self.before = _fingerprint(self.store.path)

    def codes(self, path=None):
        db = sqlite3.connect(path or self.store.path)
        try:
            return [row[0] for row in db.execute("SELECT code FROM projects ORDER BY code")]
        finally:
            db.close()

    def edit(self, script):
        """Changes the backup the way a faulty tool could, and proves SQLite itself still calls it intact.
        Its seal is taken out, as in a backup of an earlier release, so the other checks are what is tested."""
        db = sqlite3.connect(self.backup)
        try:
            db.execute("DROP TABLE IF EXISTS backup_seal")
            db.executescript(script)
            db.commit()
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            db.close()

    def replace_backup(self, script):
        self.backup.unlink()
        self.edit(script)

    def restore(self, expected=200, name=None):
        return self.post("/api/backups/restore", {"name": name or self.name}, expected)

    def assert_refused(self, says=""):
        answer = self.restore(400)
        self.assertEqual(answer["restore"], {"outcome": "refused", "copies": []})
        self.assertIn("nothing was changed", answer["error"])
        self.assertIn(says, answer["error"])
        self.assert_untouched()
        return answer["error"]

    def assert_untouched(self):
        self.assertEqual(_fingerprint(self.store.path), self.before)
        self.assertEqual(self.codes(), ["GENERAL", "KEEP", "LATER"])
        self.assertIsNone(self.get("/api/backups")["recovery"])
        self.assertEqual([p.name for p in self.data.iterdir() if p.name not in ("local-ai.sqlite3", "backups", "local-ai-settings.json")
                          and not p.name.endswith(".json")], [], "no working copy is left")

    def safety(self):
        return [backup_dir(self.store) / b["name"] for b in self.get("/api/backups")["backups"] if "before restore" in b["name"]]

    def late(self, error=None, keep_failing=False):
        """Store.setup fails once (or always) on the live database, which only happens after the replacement."""
        real, seen = Store.setup, []

        def setup(store):
            if store.path == self.store.path and (keep_failing or not seen):
                seen.append(self.codes())
                raise error or sqlite3.OperationalError("late fault")
            real(store)
        self.seen = seen
        return mock.patch.object(Store, "setup", setup)

    def broken_rollback(self, how="raise"):
        real = storage._copy_database

        def copy(source, target):
            if Path(target) == self.store.path and "before restore" in str(source):
                if how == "raise":
                    raise OSError("the copy can't be read")
                return real(self.backup, target)       # says it worked, but it is the wrong data
            real(source, target)
        return mock.patch.object(storage, "_copy_database", copy)


def without_column(db_path, table, column):
    db = sqlite3.connect(db_path)
    try:
        keep = ", ".join(f'"{row[1]}"' for row in db.execute(f"PRAGMA table_info({table})") if row[1] != column)
    finally:
        db.close()
    return f"CREATE TABLE kept AS SELECT {keep} FROM {table}; DROP TABLE {table}; ALTER TABLE kept RENAME TO {table};"


class RefusedBeforeAnythingChanges(RestoreHarness, unittest.TestCase):
    def test_gpts_case_a_ledger_without_its_text(self):
        self.edit("ALTER TABLE ledger DROP COLUMN body")
        self.assertIn("ledger.body", self.get("/api/backups")["backups"][0]["problem"], "the list says so before anyone tries")
        self.assert_refused("ledger.body")
        self.post("/api/ledger", {"project_code": "KEEP", "status": "held", "body": "Still saves", "source": "Jason"})

    def test_every_table_and_every_column_is_needed(self):
        rollback = self.root / "rollback.sqlite3"
        self.store.backup_to(rollback)
        whole = self.backup.read_bytes()
        for table, columns in storage._current_schema().items():
            for column in [None, *(c[0] for c in columns)]:
                if (table, column) == ("messages", "evidence"):
                    continue        # 0.1.6 did not have it: covered below
                with self.subTest(table=table, column=column):
                    self.backup.write_bytes(whole)
                    self.edit(f"DROP TABLE {table}" if column is None else without_column(self.backup, table, column))
                    with self.assertRaises(RestoreFailed) as caught:
                        self.store.restore_from(self.backup, rollback=rollback)
                    self.assertEqual(caught.exception.outcome, "refused")
                    self.assertEqual(_fingerprint(self.store.path), self.before)

    def test_records_that_belong_to_nothing(self):
        whole = self.backup.read_bytes()
        for table, script in {
            "ledger": "UPDATE ledger SET project_code='GONE'",
            "messages": "UPDATE messages SET project_code='GONE' WHERE id=1",
            "messages in no chat": "UPDATE messages SET conversation_id=99 WHERE id=1",
            "messages in another project's chat": "INSERT INTO conversations VALUES (50,'GENERAL','x','2026'); UPDATE messages SET conversation_id=50",
            "conversations": "UPDATE conversations SET project_code='GONE'",
            "sources": "UPDATE sources SET project_code='GONE'",
            "ledger_changes": "UPDATE ledger_changes SET entry_id=99",
            "ledger_changes in another project": "UPDATE ledger_changes SET project_code='GENERAL'",
            "source_passages": "UPDATE source_passages SET source_id=99",
            "a deleted project": "DELETE FROM projects WHERE code='KEEP'",
        }.items():
            with self.subTest(table):
                self.backup.write_bytes(whole)
                self.edit(script)
                self.assert_refused("belongs to nothing")

    def test_values_that_are_missing_or_not_text(self):
        whole = self.backup.read_bytes()
        loose = "CREATE TABLE kept AS SELECT * FROM {0}; DROP TABLE {0}; CREATE TABLE {0} (id INTEGER PRIMARY KEY AUTOINCREMENT, {1}); INSERT INTO {0} SELECT * FROM kept; DROP TABLE kept;"
        ledger = loose.format("ledger", "project_code TEXT, status TEXT, body TEXT, source TEXT, created_at TEXT")
        for script in (ledger + "UPDATE ledger SET body=NULL", ledger + "UPDATE ledger SET body=x'00ff'", "UPDATE messages SET evidence=x'00ff' WHERE id=1",
                       "UPDATE sources SET body=x'00ff'"):
            with self.subTest(script[-50:]):
                self.backup.write_bytes(whole)
                self.edit(script)
                self.assert_refused("is missing something it needs")
        self.backup.write_bytes(whole)
        self.edit("UPDATE messages SET content=CAST(x'ff41' AS TEXT) WHERE id=1")
        self.assert_refused()

    def test_tables_that_look_right_but_cannot_be_saved_to(self):
        whole = self.backup.read_bytes()
        remade = ("CREATE TABLE kept AS SELECT * FROM {0}; DROP TABLE {0}; CREATE TABLE {0} ({1}); INSERT INTO {0} SELECT * FROM kept; DROP TABLE kept;")
        for what, script in {
            "a rule that stops every save": "CREATE TRIGGER stop BEFORE INSERT ON ledger BEGIN SELECT RAISE(ABORT, 'no more'); END",
            "a rule that empties what is saved": "CREATE TRIGGER wipe AFTER INSERT ON ledger BEGIN UPDATE ledger SET body='' WHERE id=NEW.id; END",
            "an extra column that must be filled in": remade.format("ledger", "id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT, status TEXT, body TEXT, source TEXT, created_at TEXT, extra TEXT")
                .replace("INSERT INTO ledger SELECT * FROM kept", "INSERT INTO ledger SELECT *, 'x' FROM kept").replace("extra TEXT", "extra TEXT NOT NULL"),
            "saved sources that may repeat": remade.format("sources", "id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT, name TEXT, body TEXT, text_digest TEXT, created_at TEXT"),
            "numbers that are not given out": remade.format("conversations", "id TEXT PRIMARY KEY, project_code TEXT, title TEXT, created_at TEXT")
                + "UPDATE conversations SET id=CAST(id AS TEXT)",
        }.items():
            with self.subTest(what):
                self.backup.write_bytes(whole)
                self.edit(script)
                self.assert_refused()

    def test_the_copy_of_the_current_data_fails_first(self):
        for error in (sqlite3.OperationalError("disk is full"), OSError("disk is full")):
            with mock.patch.object(Store, "backup_to", side_effect=error):
                self.assert_refused("disk is full")

    def test_the_note_cannot_be_written(self):
        with mock.patch.object(Path, "write_text", side_effect=PermissionError("read-only")):
            self.assert_refused("read-only")

    def test_a_copy_that_does_not_hold_the_current_data_is_not_trusted(self):
        with self.assertRaises(RestoreFailed) as caught:
            self.store.restore_from(self.backup, rollback=self.backup)      # it lacks LATER
        self.assertEqual(caught.exception.outcome, "refused")
        self.assert_untouched()


class EarlierReleasesStillRestore(RestoreHarness, unittest.TestCase):
    def check_old(self):
        self.restore()
        self.assertEqual(self.codes(), ["GENERAL", "OLD"])
        old = self.project("OLD")
        self.assertEqual((old["project"]["instructions"], [m["content"] for m in old["messages"]], [e["body"] for e in old["ledger"]]),
                         ("Be kind", ["Old Q", "Old A"], ["Old hold"]))
        self.chat("New question", code="OLD")
        self.post("/api/ledger", {"project_code": "OLD", "status": "held", "body": "New", "source": "Jason"})

    def test_the_first_release(self):
        self.replace_backup(FIRST)
        self.check_old()

    def test_the_release_with_saved_sources(self):
        self.replace_backup(WITH_SOURCES)
        self.check_old()
        self.assertEqual(self.store.search_sources("OLD", "harbor")[0]["text"], "Old harbor notes")

    def test_0_1_6_without_separate_excerpts(self):
        self.edit("ALTER TABLE messages DROP COLUMN evidence")
        self.restore()
        self.assertEqual(self.codes(), ["GENERAL", "KEEP"])
        self.assertIn("An excerpt", self.project("KEEP")["messages"][0]["content"])

    def test_additions_from_a_later_release_are_kept(self):
        self.edit("CREATE TABLE future (id INTEGER PRIMARY KEY, note TEXT); INSERT INTO future VALUES (1,'kept'); "
                  "ALTER TABLE ledger ADD COLUMN mood TEXT; UPDATE messages SET conversation_id=NULL WHERE id=2")
        self.restore()
        db = sqlite3.connect(self.store.path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT note FROM future").fetchall(), [("kept",)])
        self.assertEqual([c["title"] for c in self.store.conversations("KEEP")], ["Earlier chat", "A question"])

    def test_a_backup_saved_in_another_journal_mode(self):
        self.edit("PRAGMA journal_mode=WAL")
        self.restore()
        self.assertEqual(self.codes(), ["GENERAL", "KEEP"])
        self.assertEqual([p.name for p in self.data.glob("*-wal")], [])


class FailsAfterTheReplacement(RestoreHarness, unittest.TestCase):
    """The live file is really replaced, then something goes wrong."""

    def test_the_earlier_data_is_put_back_and_checked(self):
        for error in (sqlite3.OperationalError("late fault"), OSError("late fault"), RuntimeError("late fault")):
            with self.subTest(type(error).__name__), self.late(error, keep_failing=True):
                answer = self.restore(400)
                self.assertEqual(self.seen, [["GENERAL", "KEEP"]], "the live data really had been replaced")
            self.assertEqual(answer["restore"]["outcome"], "rolled_back")
            self.assertIn("is the same as before it started", answer["error"])
            self.assertNotIn("nothing was changed", answer["error"])
            self.assert_untouched()

    def test_a_replacement_that_is_not_what_was_asked_for(self):
        real, other = storage._copy_database, self.data / "other.sqlite3"
        Store(other)

        def copy(source, target):
            real(other if str(source).endswith(".restoring") else source, target)
        with mock.patch.object(storage, "_copy_database", copy):
            answer = self.restore(400)
        other.unlink()
        self.assertEqual(answer["restore"]["outcome"], "rolled_back")
        self.assertIn("does not match the backup", answer["error"])
        self.assert_untouched()

    def test_gpts_case_the_earlier_data_cannot_be_put_back(self):
        for how in ("raise", "wrong data"):
            with self.subTest(how), self.late(), self.broken_rollback(how):
                answer = self.restore(500)
            safety = self.safety()[0]
            self.assertEqual(answer["restore"], {"outcome": "recovery_required", "copies": [str(safety.resolve())]})
            self.assertIn("RECOVERY NEEDED", answer["error"])
            self.assertIn(str(safety.resolve()), answer["error"])
            self.assertNotIn("nothing was changed", answer["error"])
            self.assertEqual(self.codes(), ["GENERAL", "KEEP"], "what is live is as described: the older backup")
            self.assertEqual(self.codes(safety), ["GENERAL", "KEEP", "LATER"])
            self.assertEqual(_fingerprint(safety), self.before)

            self.start_app()                # still known after the app is closed and opened again
            for place in ("/api/bootstrap", "/api/backups"):
                recovery = self.get(place)["recovery"]
                self.assertEqual((recovery["state"], recovery["copies"]), ("failed", [str(safety.resolve())]))
            self.restore(name=safety.name)  # and the copy it names does bring everything back
            self.assert_untouched()

    def test_a_second_failure_does_not_lose_the_first_copy(self):
        with self.late(), self.broken_rollback():
            self.restore(500)
        first = str(self.safety()[0].resolve())
        self.post("/api/projects", {"code": "SINCE", "title": "Made after the failure"})
        self.edit("CREATE TABLE extra (x)")
        with self.late():
            self.assertEqual(self.restore(400)["restore"]["outcome"], "rolled_back")
        self.assertEqual(self.get("/api/backups")["recovery"]["copies"], [first], "still needed")
        self.backup.write_bytes(self.backup.read_bytes()[:5000])
        self.assertEqual(self.restore(400)["restore"]["outcome"], "refused")
        self.assertEqual(self.get("/api/backups")["recovery"]["copies"], [first])
        with self.late(), self.broken_rollback():
            answer = self.restore(500, name=Path(first).name)
        self.assertEqual(answer["restore"]["copies"][0], first)
        self.assertEqual([self.codes(c) for c in answer["restore"]["copies"]], [["GENERAL", "KEEP", "LATER"], ["GENERAL", "KEEP", "SINCE"]])

    def test_without_a_copy_from_the_caller_one_is_made_and_kept_when_needed(self):
        own = self.data / "local-ai.sqlite3.before-restore"
        with self.late(), self.assertRaises(RestoreFailed) as caught:
            self.store.restore_from(self.backup)
        self.assertEqual((caught.exception.outcome, own.exists()), ("rolled_back", False))
        self.assert_untouched()
        real = storage._copy_database

        def copy(source, target):
            if Path(source) == own:
                raise OSError("no")
            real(source, target)
        with self.late(), mock.patch.object(storage, "_copy_database", copy), self.assertRaises(RestoreFailed) as caught:
            self.store.restore_from(self.backup)
        self.assertEqual((caught.exception.outcome, caught.exception.copies), ("recovery_required", [str(own.resolve())]))
        self.assertEqual(_fingerprint(own), self.before)

    def test_a_working_copy_that_cannot_be_deleted_does_not_turn_success_into_failure(self):
        real = Path.unlink

        def unlink(path, missing_ok=False):
            if path.name.endswith((".restoring", ".restore-note.json")) and path.exists():
                raise PermissionError(13, "in use")
            real(path, missing_ok=missing_ok)
        with mock.patch.object(Path, "unlink", unlink):
            answer = self.restore()
        self.assertEqual((answer["restored"], answer["recovery"], self.codes()), (self.name, None, ["GENERAL", "KEEP"]))

    def test_another_program_holding_the_data_ends_the_restore_instead_of_hanging(self):
        holder = sqlite3.connect(self.store.path)
        self.addCleanup(holder.close)
        holder.execute("BEGIN IMMEDIATE")
        with mock.patch.object(storage, "COPY_WAIT_SECONDS", 1):
            answer = self.restore(400)
        self.assertEqual(answer["restore"]["outcome"], "rolled_back")
        self.assertIn("another program", answer["error"])
        holder.rollback()
        self.assert_untouched()
        self.restore()

    def test_the_app_is_closed_at_the_worst_moment(self):
        """A separate process really ends, without any clean-up, just before or just after the replacement."""
        code = """if 1:
            import os, sys
            sys.path.insert(0, sys.argv[1])
            from pathlib import Path
            from local_ai import storage
            store = storage.Store(Path(sys.argv[2]))
            real = storage._copy_database
            def copy(source, target):
                if Path(target) == store.path:
                    if sys.argv[5] == "after": real(source, target)
                    os._exit(7)
                real(source, target)
            storage._copy_database = copy
            store.restore_from(Path(sys.argv[3]), rollback=Path(sys.argv[4]))
        """
        rollback = backup_dir(self.store) / "LAI BACKUP 2026-11-14 120000 before restore.sqlite3"
        self.store.backup_to(rollback)
        for moment, codes in (("before", ["GENERAL", "KEEP", "LATER"]), ("after", ["GENERAL", "KEEP"])):
            with self.subTest(moment):
                run = subprocess.run([sys.executable, "-c", code, str(REPO), str(self.store.path), str(self.backup), str(rollback), moment],
                                     capture_output=True, text=True, timeout=60)
                self.assertEqual(run.returncode, 7, run.stderr)
                self.start_app()
                self.assertEqual(self.codes(), codes)
                recovery = self.get("/api/bootstrap")["recovery"]
                self.assertEqual((recovery["state"], recovery["copies"]), ("replacing", [str(rollback.resolve())]))
                self.assertIn("closed while a backup was being restored", recovery["message"])
                self.restore(name=rollback.name)
                self.assertEqual(_fingerprint(self.store.path), self.before)
                self.assertIsNone(self.get("/api/bootstrap")["recovery"])

    def test_a_damaged_note_is_not_ignored(self):
        self.store._note_path.write_text("{cut", encoding="utf-8")
        self.assertIn("before restore", self.get("/api/backups")["recovery"]["message"])
        self.restore()
        self.assertIsNone(self.get("/api/backups")["recovery"])


class NothingIsLostInBetween(RestoreHarness, unittest.TestCase):
    def test_a_change_during_a_restore_is_refused_not_lost(self):
        real, answers = Store.restore_from, []

        def slow(store, path, rollback=None):
            answers.append(self.request("POST", "/api/projects", {"code": "MIDDLE", "title": "x"}))
            answers.append(self.request("POST", "/api/ledger", {"project_code": "KEEP", "status": "proposed", "body": "x", "source": ""}))
            real(store, path, rollback)
        with mock.patch.object(Store, "restore_from", slow):
            self.restore()
        self.assertEqual([status for status, _ in answers], [400, 400])
        self.assertIn("being restored", json.loads(answers[0][1])["error"])
        self.post("/api/projects", {"code": "MIDDLE", "title": "Works again"})

    def test_a_reply_is_saved_before_a_restore_can_start(self):
        """The model has answered, but the answer is not in the database yet."""
        for route in ("/api/chat", "/api/chat/stream"):
            with self.subTest(route):
                FakeLlamaCpp.reply_text = words(3)
                real, answers = Store.save_exchange, []

                def save(store, *args, **more):
                    answers.append(self.request("POST", "/api/backups/restore", {"name": self.name}))
                    return real(store, *args, **more)
                with mock.patch.object(Store, "save_exchange", save):
                    status, _ = self.request("POST", route, {"project_code": "LATER", "prompt": "Late", "request_id": "between-0001"})
                self.assertEqual((status, answers[0][0]), (200, 400))
                self.assertIn("Wait for the current reply", json.loads(answers[0][1])["error"])
        self.assertEqual(len(self.project("LATER")["messages"]), 4)

    def test_replies_and_changes_work_again_after_every_kind_of_failure(self):
        with mock.patch.object(Store, "restore_from", side_effect=RestoreFailed("x", "recovery_required", ["y"])):
            self.assertEqual(self.restore(500)["restore"]["copies"], ["y"])
        self.edit("ALTER TABLE ledger DROP COLUMN body")
        self.restore(400)
        self.chat("Still here", code="LATER")
        self.post("/api/backups/create", {})

    def test_a_database_error_elsewhere_gets_an_answer(self):
        with mock.patch.object(Store, "add_entry", side_effect=sqlite3.OperationalError("disk I/O error")):
            answer = self.post("/api/ledger", {"project_code": "KEEP", "status": "held", "body": "x", "source": "y"}, 500)
        self.assertIn("disk I/O error", answer["error"])


if __name__ == "__main__":
    unittest.main()
