"""Backup queue: validate-first restore, serialized backup/restore, rollback. Synthetic data, fake model only."""

import hashlib
import threading
import unittest
from unittest import mock

from local_ai import storage
from local_ai.server import BACKUP_NAME, _Generating, backup_dir
from local_ai.storage import Store
from test_workspace import Harness


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BackupQueueTests(Harness, unittest.TestCase):
    def codes(self):
        return [p["code"] for p in self.get("/api/projects")]

    def test_simultaneous_backups_are_all_kept_whole(self):
        self.post("/api/projects", {"code": "QUEUE", "title": "Queue test"})
        created, problems = [], []

        def make():
            try:
                created.append(self.post("/api/backups/create", {})["created"])
            except AssertionError as exc:
                problems.append(str(exc))

        threads = [threading.Thread(target=make) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(problems, [])
        self.assertEqual(len(set(created)), 6, "each backup needs its own file")
        listing = {b["name"]: b for b in self.get("/api/backups")["backups"]}
        for name in created:
            self.assertEqual(listing[name]["problem"], "")
            self.assertEqual(listing[name]["projects"], 2)

    def test_an_interrupted_backup_leaves_no_file_that_looks_finished(self):
        real = storage._copy_database

        def half_then_fail(_source, target):
            target.write_bytes(b"half a database")
            raise OSError("disk full (simulated)")

        with mock.patch.object(storage, "_copy_database", half_then_fail):
            status, _ = self.request("POST", "/api/backups/create", {})
        self.assertNotEqual(status, 200)
        self.assertEqual(self.get("/api/backups")["backups"], [])
        self.assertEqual([p.name for p in backup_dir(self.store).iterdir()], [])
        self.assertIs(storage._copy_database, real)

    def test_a_backup_that_cannot_be_upgraded_never_touches_the_live_data(self):
        self.post("/api/projects", {"code": "KEEP", "title": "Keep me"})
        name = self.post("/api/backups/create", {})["created"]
        self.post("/api/projects", {"code": "LATER", "title": "Added later"})
        before = digest(self.store.path)
        real_setup = Store.setup

        def setup(store):
            if store.path.name.endswith(".restoring"):
                raise storage.sqlite3.OperationalError("upgrade failed (simulated)")
            real_setup(store)

        with mock.patch.object(Store, "setup", setup):
            error = self.post("/api/backups/restore", {"name": name}, 400)["error"]
        self.assertIn("nothing was changed", error)
        self.assertEqual(digest(self.store.path), before)
        self.assertEqual(self.codes(), ["GENERAL", "KEEP", "LATER"])
        self.assertFalse(list(self.data.glob("*.restoring")))
        self.chat("Still working after the refused restore")

    def test_a_restore_that_fails_late_is_rolled_back(self):
        self.post("/api/projects", {"code": "KEEP", "title": "Keep me"})
        name = self.post("/api/backups/create", {})["created"]
        self.post("/api/projects", {"code": "LATER", "title": "Added later"})
        real_setup, failed = Store.setup, []

        def setup(store):
            if store.path == self.store.path and not failed:
                failed.append(True)          # the live copy has been replaced: fail once, now
                raise storage.sqlite3.OperationalError("failed after the copy (simulated)")
            real_setup(store)

        with mock.patch.object(Store, "setup", setup):
            self.post("/api/backups/restore", {"name": name}, 400)
        self.assertEqual(failed, [True])
        self.assertEqual(self.codes(), ["GENERAL", "KEEP", "LATER"], "the pre-restore data must be back")
        safety = [b["name"] for b in self.get("/api/backups")["backups"] if "before restore" in b["name"]]
        self.assertEqual(len(safety), 1)
        self.assertTrue(BACKUP_NAME.fullmatch(safety[0]))

    def test_restore_then_undo_still_round_trips(self):
        self.post("/api/projects", {"code": "ONE", "title": "One"})
        name = self.post("/api/backups/create", {})["created"]
        self.post("/api/projects", {"code": "TWO", "title": "Two"})
        safety = self.post("/api/backups/restore", {"name": name})["safety_backup"]
        self.assertEqual(self.codes(), ["GENERAL", "ONE"])
        self.post("/api/backups/restore", {"name": safety})
        self.assertEqual(self.codes(), ["GENERAL", "ONE", "TWO"])
        self.assertFalse(list(self.data.glob("*.restoring")) + list(backup_dir(self.store).glob("*.part")))


class GeneratingPauseTests(unittest.TestCase):
    def test_no_reply_starts_while_a_restore_runs(self):
        generating = _Generating()
        with generating.paused_for("busy"):
            with self.assertRaisesRegex(ValueError, "being restored"):
                with generating:
                    pass
        with generating:                     # allowed again afterwards
            self.assertEqual(generating.count, 1)
        self.assertEqual(generating.count, 0)

    def test_a_restore_does_not_start_during_a_reply(self):
        generating = _Generating()
        with generating:
            with self.assertRaisesRegex(ValueError, "busy"):
                with generating.paused_for("busy"):
                    pass
        self.assertFalse(generating.paused)


if __name__ == "__main__":
    unittest.main()
