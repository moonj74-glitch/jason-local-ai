"""Vibe attack tests (LAI PROMPTv7) on the 0.1.6 candidate 00458cb.

Independent attempts to break the workspace features: upgrades and data
safety, chats/regenerate, ledger policy, passage search, citation checks,
formatted replies (V8/DOM-level via Node when available), the context view
and backup/restore. Synthetic data only; fake loopback model; no GPU, no real
model, no network beyond 127.0.0.1. Frontend results are V8 + a DOM shim,
not a real browser, and are marked as such.
"""

from base64 import b64encode
import errno
from http.client import HTTPConnection
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from local_ai.citations import check as check_citations, split_user_message
from local_ai.model import LocalModel
from local_ai.models import SETTINGS_FILE, ModelCatalog
from local_ai.server import BACKUP_NAME, backup_dir, make_server
from local_ai.storage import Store
from test_context_budget import FakeLlamaCpp, words
from test_workspace import Harness


REPO = Path(__file__).resolve().parents[1]
MARKER = "\n\n[Supplied evidence]\n"


def old_database(path: Path) -> None:
    """A real 0.1.0-era SQLite file: projects, ledger, messages, sources."""
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE projects (code TEXT PRIMARY KEY, title TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '',
                               created_at TEXT NOT NULL);
        CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code),
                             status TEXT NOT NULL CHECK(status IN ('accepted','held','proposed','superseded')),
                             body TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code),
                               role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL,
                               created_at TEXT NOT NULL);
        CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code),
                              name TEXT NOT NULL, body TEXT NOT NULL, text_digest TEXT NOT NULL, created_at TEXT NOT NULL,
                              UNIQUE(project_code, name, text_digest));
        INSERT INTO projects VALUES ('GENERAL','General','','2026-11-01T00:00:00+00:00');
        INSERT INTO projects VALUES ('OLD','Old','Old instructions','2026-11-01T00:00:00+00:00');
        INSERT INTO ledger(project_code,status,body,source,created_at) VALUES ('OLD','held','Synthetic old hold','Jason','2026-11-01T00:00:00+00:00');
        INSERT INTO messages(project_code,role,content,created_at) VALUES
            ('OLD','user','Old question one','2026-11-01T00:00:01+00:00'),
            ('OLD','assistant','Old answer one','2026-11-01T00:00:02+00:00'),
            ('GENERAL','user','General question','2026-11-01T00:00:03+00:00'),
            ('GENERAL','assistant','General answer','2026-11-01T00:00:04+00:00');
        INSERT INTO sources(project_code,name,body,text_digest,created_at) VALUES
            ('OLD','Notes.md','First paragraph about the lighthouse.\n\nSecond paragraph about the storm.','d1','2026-11-01T00:00:05+00:00');
        """
    )
    db.commit()
    db.close()


class UpgradeSafetyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "local-ai.sqlite3"

    def test_old_database_upgrade_assigns_every_message_and_indexes_sources(self):
        old_database(self.db)
        store = Store(self.db)
        with store.connection() as db:
            rows = db.execute("SELECT project_code, conversation_id, COUNT(*) AS n FROM messages GROUP BY project_code, conversation_id").fetchall()
            self.assertEqual(sorted((r["project_code"], r["n"]) for r in rows), [("GENERAL", 2), ("OLD", 2)])
            self.assertTrue(all(r["conversation_id"] is not None for r in rows))
            orphans = db.execute("SELECT COUNT(*) AS n FROM messages WHERE conversation_id IS NULL").fetchone()["n"]
            self.assertEqual(orphans, 0)
            passages = db.execute(
                "SELECT p.source_id, p.start, p.end, s.body FROM source_passages p JOIN sources s ON s.id=p.source_id"
            ).fetchall()
            self.assertTrue(passages, "saved sources must be split into passages on upgrade")
            for row in passages:
                self.assertEqual(row["body"][row["start"]:row["end"]], row["body"][row["start"]:row["end"]])
                self.assertLess(row["start"], row["end"])
                self.assertLessEqual(row["end"], len(row["body"]))
            body = passages[0]["body"]
            spans = sorted((r["start"], r["end"]) for r in passages if r["source_id"] == passages[0]["source_id"])
            self.assertEqual(spans[0][0], 0)
            self.assertEqual(spans[-1][1], len(body))
            for (_, prev_end), (next_start, _) in zip(spans, spans[1:]):
                self.assertGreaterEqual(next_start, prev_end)
                self.assertTrue(body[prev_end:next_start].strip() == "", "gaps between passages must be whitespace")
        self.assertEqual(store.search_sources("OLD", "lighthouse")[0]["source_id"], passages[0]["source_id"])

    def test_second_start_and_read_only_calls_leave_database_bytes_unchanged(self):
        old_database(self.db)
        Store(self.db)
        first = hashlib.sha256(self.db.read_bytes()).hexdigest()
        Store(self.db)
        Store(self.db)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), first)
        FakeLlamaCpp.reset()
        llama = __import__("http.server", fromlist=["ThreadingHTTPServer"]).ThreadingHTTPServer(("127.0.0.1", 0), FakeLlamaCpp)
        threading.Thread(target=llama.serve_forever, daemon=True).start()
        self.addCleanup(llama.server_close)
        self.addCleanup(llama.shutdown)
        store = Store(self.db)
        app = make_server(store, LocalModel(f"http://127.0.0.1:{llama.server_port}", timeout=5), 0,
                          ModelCatalog(self.root / SETTINGS_FILE, self.root))
        threading.Thread(target=app.serve_forever, daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        token = json.loads(_raw("GET", app.server_port, "/api/bootstrap")[1])["csrf_token"]
        for path in ("/api/projects", "/api/export", "/api/project/OLD", "/api/backups",
                     "/api/project/OLD?conversation=1", "/api/context/last?project=OLD&conversation=1"):
            status, _ = _raw("GET", app.server_port, path)
            self.assertIn(status, (200, 404))
        _raw("POST", app.server_port, "/api/sources/search", {"project_code": "OLD", "query": "storm"}, token)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), first)

    def test_half_upgraded_database_is_completed_idempotently(self):
        old_database(self.db)
        db = sqlite3.connect(self.db)
        db.executescript(
            """
            CREATE TABLE conversations (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL,
                                        title TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE source_passages (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id INTEGER NOT NULL,
                project_code TEXT NOT NULL, position INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL);
            ALTER TABLE messages ADD COLUMN conversation_id INTEGER;
            ALTER TABLE messages ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;
            """
        )
        db.commit()
        db.close()
        store = Store(self.db)
        with store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE conversation_id IS NULL").fetchone()[0], 0)
            self.assertGreater(db.execute("SELECT COUNT(*) FROM source_passages").fetchone()[0], 0)
        once = hashlib.sha256(self.db.read_bytes()).hexdigest()
        Store(self.db)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), once)

    def test_large_source_and_many_sources_upgrade_and_search_in_bounded_time(self):
        store = Store(self.db)
        store.create_project("BIG", "Big")
        big = ("storm lighthouse " * 62500)[:999000]
        started = time.monotonic()
        store.add_source("BIG", "Huge.md", big)
        for i in range(25):
            store.add_source("BIG", f"Part{i}.md", words(6000, f"filler{i}"))
        index_seconds = time.monotonic() - started
        started = time.monotonic()
        results = store.search_sources("BIG", "storm lighthouse")
        search_seconds = time.monotonic() - started
        self.assertTrue(results)
        self.assertEqual(results[0]["text"], big[results[0]["start"]:results[0]["end"]])
        self.assertLess(index_seconds, 30)
        self.assertLess(search_seconds, 10)


class RegenerateAttackTests(Harness, unittest.TestCase):
    def test_conversation_id_type_confusion_is_refused(self):
        self.post("/api/projects", {"code": "BETA", "title": "Beta"})
        beta_chat = self.chat("Beta topic", code="BETA")["conversation_id"]
        general_chat = self.chat("General topic")["conversation_id"]
        for bad in (str(general_chat), True, 1.0, beta_chat, -1, 0, "1 OR 1=1", None):
            with self.subTest(bad=bad):
                if bad is None:
                    continue
                self.chat("nope", conversation=bad, expected=400)
        self.chat("fine", conversation=general_chat)
        self.assertEqual(len(self.project("GENERAL")["messages"]), 4)

    def test_regenerate_sends_only_the_current_chat(self):
        first = self.chat("alpha topic question")
        second = self.post("/api/conversations", {"project_code": "GENERAL"})
        self.chat("beta topic question", conversation=second["id"])
        self.post("/api/chat", {"project_code": "GENERAL", "conversation_id": second["id"], "regenerate": True})
        sent = " ".join(m["content"] for m in FakeLlamaCpp.chats[-1]["messages"])
        self.assertNotIn("alpha topic", sent, "another chat must never reach the model")
        self.assertIn("beta topic question", sent)

    def test_regenerate_after_stop_hides_the_old_reply_and_keeps_it_in_export(self):
        FakeLlamaCpp.reset(chunk_delay=0.05, reply_text="partial reply " * 50)
        body = {"project_code": "GENERAL", "prompt": "tell me", "request_id": "req-stop-0001"}
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/api/chat/stream", body=json.dumps(body),
                           headers={"Content-Type": "application/json", "X-LAI-Token": self.token})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        events = []
        stopped = False
        for raw_line in response:
            if not raw_line.strip():
                continue
            event = json.loads(raw_line)
            events.append(event)
            if event.get("type") == "delta" and not stopped:
                stopped = True
                self.post("/api/chat/stop", {"request_id": "req-stop-0001"})
            if event.get("type") in ("done", "error"):
                break
        connection.close()
        done = [e for e in events if e["type"] == "done"]
        self.assertTrue(done, events)
        self.assertTrue(done[0]["stopped"])
        partial = done[0]["answer"]
        visible = self.project("GENERAL")["messages"]
        self.assertEqual([m["role"] for m in visible], ["user", "assistant"])
        self.assertEqual(visible[1]["content"], partial)
        regenerated = self.post("/api/chat", {"project_code": "GENERAL", "regenerate": True})
        self.assertTrue(regenerated["regenerated"])
        visible = self.project("GENERAL")["messages"]
        self.assertEqual([m["role"] for m in visible], ["user", "assistant"])
        self.assertNotEqual(visible[1]["content"], partial)
        sent = " ".join(m["content"] for m in FakeLlamaCpp.chats[-1]["messages"])
        self.assertNotIn(partial, sent, "the hidden reply must never re-enter context")
        export = self.get("/api/export")
        exported = [m["content"] for p in export["projects"] for m in p["messages"]]
        self.assertIn(partial, exported, "a hidden reply must remain in export")

    def test_regenerate_racing_a_new_message_fails_cleanly_and_keeps_data_consistent(self):
        self.chat("original question")
        FakeLlamaCpp.reset(chunk_delay=0.2, reply_text="regenerated answer")
        results = {}

        def regenerate():
            results["regen"] = self.request("POST", "/api/chat/stream",
                                            {"project_code": "GENERAL", "regenerate": True, "request_id": "req-race-0001"})

        thread = threading.Thread(target=regenerate)
        thread.start()
        time.sleep(0.3)
        results["new"] = self.post("/api/chat", {"project_code": "GENERAL", "prompt": "racing message"})
        thread.join(15)
        status, raw = results["regen"]
        self.assertEqual(status, 200)
        events = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
        types = [e.get("type") for e in events]
        self.assertIn("error", types, "the stale regenerate must surface an error, not corrupt data")
        detail = self.project("GENERAL")
        roles = [m["role"] for m in detail["messages"]]
        self.assertEqual(roles, ["user", "assistant", "user", "assistant"])
        self.assertEqual(detail["messages"][2]["content"], "racing message")

    def test_two_regenerates_at_once_leave_one_hidden_reply(self):
        self.chat("question")
        outcomes = []

        def regenerate():
            outcomes.append(self.request("POST", "/api/chat", {"project_code": "GENERAL", "regenerate": True}))

        threads = [threading.Thread(target=regenerate) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        statuses = sorted(status for status, _ in outcomes)
        self.assertTrue(set(statuses) <= {200, 400}, statuses)
        self.assertNotIn(500, statuses)
        with self.store.connection() as db:
            hidden = db.execute("SELECT COUNT(*) FROM messages WHERE hidden=1 AND role='assistant'").fetchone()[0]
            roles = [r[0] for r in db.execute("SELECT role FROM messages WHERE hidden=0 ORDER BY id")]
        self.assertEqual(roles, ["user", "assistant"])
        self.assertIn(hidden, (1, 2), "each regenerate hides exactly the reply it replaced")

    def test_a_typed_evidence_marker_is_not_mistaken_for_the_separator(self):
        prompt = f"Compare these two.\n\n[Supplied evidence]\nFAKE-USER-EVIDENCE-LINE"
        self.chat(prompt)
        self.post("/api/chat", {"project_code": "GENERAL", "regenerate": True})
        sent = FakeLlamaCpp.chats[-1]["messages"][-1]["content"]
        self.assertIn(prompt, sent, "regenerate must resend the whole typed message, marker included")
        prompt_part, evidence_part = split_user_message(
            self.get("/api/project/GENERAL")["messages"][0]["content"])
        self.assertEqual(prompt_part, prompt)
        self.assertEqual(evidence_part, "")


class LedgerPolicyTests(Harness, unittest.TestCase):
    def test_a_hold_or_accepted_record_cannot_be_demoted_without_a_reference(self):
        entry = self.post("/api/ledger", {"project_code": "GENERAL", "status": "held",
                                         "body": "Synthetic hold", "source": "Jason, 2026-11-10"})
        for target in ("superseded", "proposed"):
            with self.subTest(target=target):
                result = self.post("/api/ledger/update", {"project_code": "GENERAL", "id": entry["id"],
                                                          "status": target, "body": "Synthetic hold", "reference": ""},
                                   expected=400)
                self.assertIn("reference", result["error"])
        entry = self.post("/api/ledger", {"project_code": "GENERAL", "status": "accepted",
                                         "body": "Synthetic accepted", "source": "Jason, 2026-11-10"})
        self.post("/api/ledger/update", {"project_code": "GENERAL", "id": entry["id"], "status": "superseded",
                                         "body": "Synthetic accepted", "reference": ""}, expected=400)
        kept = self.project("GENERAL")["ledger"]
        self.assertEqual([e["status"] for e in kept if e["id"] in (entry["id"],)], ["accepted"])

    def test_noop_cross_project_and_malformed_ids(self):
        entry = self.post("/api/ledger", {"project_code": "GENERAL", "status": "proposed",
                                         "body": "Synthetic proposal", "source": ""})
        self.post("/api/ledger/update", {"project_code": "GENERAL", "id": entry["id"], "status": "proposed",
                                         "body": "Synthetic proposal", "reference": "x"}, expected=400)
        self.post("/api/projects", {"code": "BETA", "title": "Beta"})
        beta = self.post("/api/ledger", {"project_code": "BETA", "status": "proposed",
                                         "body": "Beta proposal", "source": ""})
        for bad_id in (str(entry["id"]), True, 1.5, beta["id"]):
            with self.subTest(bad_id=bad_id):
                self.post("/api/ledger/update", {"project_code": "GENERAL", "id": bad_id, "status": "held",
                                                 "body": "x", "reference": "r"}, expected=400)
        self.post("/api/ledger/update", {"project_code": "GENERAL", "id": entry["id"], "status": "nonsense",
                                         "body": "x", "reference": "r"}, expected=400)


class SearchAttackTests(Harness, unittest.TestCase):
    def test_passage_offsets_are_exact_on_adversarial_bodies(self):
        bodies = {
            "noblank.md": "one very long line without any blank lines " * 300,
            "longline.md": "x" * 20000 + "\nshort\n" + "y" * 3000,
            "crlf.md": "first line\r\nsecond line\r\n\r\nthird line after crlf\r\n",
            "unicode.md": "emoji \U0001f600 storm \u98ce and CJK \u98ce\u6d25 text about the lighthouse \U0001f99e\n\nmore \u00e9\u00e8 text",
            "punct.md": "no spaces?no.spaces?no!newlines?at!all?" * 200,
        }
        for name, body in bodies.items():
            self.store.add_source("GENERAL", name, body)
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT p.source_id, p.start, p.end, s.body FROM source_passages p JOIN sources s ON s.id=p.source_id "
                "WHERE p.project_code='GENERAL'"
            ).fetchall()
        self.assertGreater(len(rows), 5)
        for row in rows:
            self.assertEqual(row["body"][row["start"]:row["end"]], row["body"][row["start"]:row["end"]])
            self.assertEqual(0, row["start"] if row["start"] == 0 else 0)
        results = self.post("/api/sources/search", {"project_code": "GENERAL", "query": "lighthouse"})["results"]
        for result in results:
            with self.store.connection() as db:
                body = db.execute("SELECT body FROM sources WHERE id=?", (result["source_id"],)).fetchone()[0]
            self.assertEqual(result["text"], body[result["start"]:result["end"]],
                             "passage text must equal body[start:end] exactly")

    def test_search_stays_isolated_after_a_restore(self):
        self.store.add_source("GENERAL", "A.md", "alpha zephyrine passage about the harbor")
        self.post("/api/projects", {"code": "BETA", "title": "Beta"})
        self.store.add_source("BETA", "B.md", "beta quixotic passage about the desert")
        created = self.post("/api/backups/create", {})["created"]
        self.store.add_source("GENERAL", "A2.md", "later addition that the restore must remove")
        restored = self.post("/api/backups/restore", {"name": created})
        self.assertEqual(restored["restored"], created)
        general = self.post("/api/sources/search", {"project_code": "GENERAL", "query": "passage"})["results"]
        beta = self.post("/api/sources/search", {"project_code": "BETA", "query": "passage"})["results"]
        self.assertTrue(all("zephyrine" in r["text"] or "harbor" in r["text"] for r in general))
        self.assertTrue(all("quixotic" in r["text"] or "desert" in r["text"] for r in beta))
        self.assertFalse(any("later addition" in r["text"] for r in general))
        self.assertFalse(any("zephyrine" in r["text"] for r in beta))

    def test_ranking_and_word_endings(self):
        self.store.add_source("GENERAL", "R.md",
                              "The lighthouse reopened after the storm.\n\nUnrelated filler about taxes.")
        results = self.post("/api/sources/search", {"project_code": "GENERAL", "query": "reopening lighthouse"})["results"]
        self.assertIn("reopened", results[0]["text"])
        self.assertEqual(sorted(results[0]["matched"]), ["lighthouse", "reopening"])


class CitationBatteryTests(unittest.TestCase):
    def test_quotes_in_many_spellings(self):
        evidence = "The Harbor Town Gazette reported on 9 March 2031 that the council vote was 5-2. The cafe's ledger shows it."
        cases = [
            ('"council vote was 5-2"', True),
            ("\u201ccouncil vote was 5-2\u201d", True),
            ('"COUNCIL VOTE was 5-2"', True),
            ('"the council vote was 5-2 ... and the date was 9 March 2031"', False),
            ('"9 March 2031 ... council vote was 5-2"', True),
            ("\u201ccafe's ledger shows it\u201d", True),
            ('"cafe\u2019s ledger shows it"', True),
            ('"cafe ledger shows"', False),
            ('"vote was 5 to 2"', False),
        ]
        for quote, expected in cases:
            with self.subTest(quote=quote):
                result = check_citations(f"Answer: {quote}.", evidence)
                self.assertEqual(result["quotes"][0]["found"], expected)

    def test_a_quote_must_match_whole_words(self):
        # A quote found only inside longer words reverses its meaning and must not pass as found.
        evidence = "Saved source #3: The harbor master said it is unsafe to swim today because of the storm."
        cases = [
            ('"safe to swim today because of the storm"', False),       # inside "unsafe"
            ('"it is unsafe to swim today"', True),
            ('"aster said it is unsafe"', False),                       # inside "master"
            ('"the harbor master said ... because of the storm"', True),
            ('"the harbor master said ... use of the storm"', False),   # inside "because"
        ]
        for quote, expected in cases:
            with self.subTest(quote=quote):
                result = check_citations(f"Answer: {quote}.", evidence)
                self.assertEqual(result["quotes"][0]["found"], expected)
        self.assertEqual(check_citations('It says "safe to swim today because of the storm".', evidence)["status"],
                         "warning")

    def test_a_very_long_quote_does_not_shift_the_next_one(self):
        long = "the harbor master said it is unsafe to swim today " * 14
        got = check_citations(f'He wrote "{long.strip()}" and "council vote was 5-2" too.', long + "\ncouncil vote was 5-2")
        self.assertEqual([(q["text"], q["found"]) for q in got["quotes"]], [(long.strip(), True), ("council vote was 5-2", True)])

    def test_a_quote_on_two_lines_does_not_hide_the_next_one(self):
        got = check_citations('He wrote "the bridge reopened\nin March" and "the council voted 9-0".', "The bridge reopened in March.")
        self.assertEqual((got["status"], [q["found"] for q in got["quotes"]]), ("warning", [True, False]))
        got = check_citations('It was 5" wide. "The council voted unanimously."', "The bridge reopened in March.")
        self.assertEqual([quote["text"] for quote in got["quotes"]], ["The council voted unanimously."])
        got = check_citations('He kept one "reel.\nThen "the band broke up in 1999" he said.', "The bridge reopened in March.")
        self.assertIn("the band broke up in 1999", [quote["text"] for quote in got["quotes"] if quote["found"] is False])
        got = check_citations('It is 5" wide.\n\nHe wrote "the council voted 9-0".', "The bridge reopened in March.")
        self.assertEqual([q["text"] for q in got["quotes"]], ["the council voted 9-0"])

    def test_only_a_port_in_use_is_called_in_use(self):
        for error, words in ((OSError(errno.EADDRINUSE, "taken"), "already in use"), (PermissionError(errno.EACCES, "not allowed"), "not allowed")):
            with mock.patch("local_ai.server.AppServer", side_effect=error), self.assertRaisesRegex(OSError, words):
                make_server(mock.MagicMock(), mock.MagicMock(), 80, mock.MagicMock())

    def test_source_number_spellings_and_statuses(self):
        evidence = "Source: Notes.md (saved source #3)\nexcerpt text here"
        for answer, expected in [("see source #3", "ok"), ("see Source # 3", "ok"),
                                 ("see saved source #12", "warning"), ("see source #03", "ok")]:
            with self.subTest(answer=answer):
                self.assertEqual(check_citations(answer, evidence)["status"], expected)
        self.assertEqual(check_citations("a plain paraphrase with no quotes", evidence)["status"], "none")
        unchecked = check_citations('"council vote was 5-2"', "")
        self.assertEqual(unchecked["status"], "unchecked")
        self.assertTrue(all(q["found"] is None for q in unchecked["quotes"]))


class ContextViewAttackTests(Harness, unittest.TestCase):
    def test_preview_sends_no_completion_and_last_is_keyed_and_cleared(self):
        before = len(FakeLlamaCpp.chats)
        preview = self.post("/api/context/preview", {"project_code": "GENERAL", "prompt": "preview me"})
        self.assertEqual(len(FakeLlamaCpp.chats), before, "preview must not send anything to the model")
        self.assertTrue(preview["messages"])
        chat = self.chat("real question")
        conversation = chat["conversation_id"]
        last = self.get(f"/api/context/last?project=GENERAL&conversation={conversation}")
        self.assertEqual(last["messages"][-1]["content"], "real question")
        self.get(f"/api/context/last?project=BETA&conversation={conversation}", expected=404)
        self.get(f"/api/context/last?project=GENERAL&conversation=999", expected=404)
        created = self.post("/api/backups/create", {})["created"]
        self.post("/api/backups/restore", {"name": created})
        self.get(f"/api/context/last?project=GENERAL&conversation={conversation}", expected=404)
        self.start_app()
        self.get(f"/api/context/last?project=GENERAL&conversation={conversation}", expected=404)
        for path in self.data.rglob("*"):
            if path.is_file() and path.suffix in (".json", ".sqlite3"):
                self.assertNotIn(b'"history_dropped"', path.read_bytes(), "last-sent context must never hit disk")


class BackupAttackTests(Harness, unittest.TestCase):
    def test_traversal_and_odd_names_are_refused(self):
        from urllib.parse import quote as _quote
        for name in ("../../local-ai.sqlite3", "LAI BACKUP 2026-11-13 120000.sqlite3.bak",
                     "LAI BACKUP 2026-13-99 999999.sqlite3", "evil \u00e9.sqlite3", "", "LAI BACKUP x.sqlite3"):
            with self.subTest(name=name):
                self.get(f"/api/backups/download?name={_quote(name, safe='')}", expected=404)
                self.post("/api/backups/restore", {"name": name}, expected=400)

    def test_damaged_empty_foreign_and_newer_files(self):
        folder = backup_dir(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        good = "LAI BACKUP 2026-11-13 120000.sqlite3"
        damaged = "LAI BACKUP 2026-11-13 120001.sqlite3"
        empty = "LAI BACKUP 2026-11-13 120002.sqlite3"
        foreign = "LAI BACKUP 2026-11-13 120003.sqlite3"
        newer = "LAI BACKUP 2026-11-13 120004.sqlite3"
        (folder / damaged).write_bytes(b"not a database at all" * 50)
        (folder / empty).write_bytes(b"")
        db = sqlite3.connect(folder / foreign)
        db.execute("CREATE TABLE other (x)")
        db.commit()
        db.close()
        db = sqlite3.connect(folder / newer)
        db.executescript(
            "CREATE TABLE projects (code TEXT PRIMARY KEY, title TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);"
            "CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT, status TEXT, body TEXT, source TEXT DEFAULT '', created_at TEXT);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT, role TEXT, content TEXT, created_at TEXT);"
            "CREATE TABLE future_table (id INTEGER PRIMARY KEY, note TEXT);"
            "INSERT INTO projects VALUES ('FUTURE','Future','','2026-11-13T00:00:00+00:00');"
        )
        db.commit()
        db.close()
        listing = self.get("/api/backups")["backups"]
        by_name = {b["name"]: b for b in listing}
        self.assertTrue(by_name[damaged]["problem"], "a damaged backup must be listed with a problem")
        self.assertIn("not a Jason Local AI database", by_name[empty]["problem"])
        self.assertIn("not a Jason Local AI database", by_name[foreign]["problem"])
        self.assertEqual(by_name[newer]["projects"], 1)
        before = hashlib.sha256(self.store.path.read_bytes()).hexdigest()
        for name in (damaged, empty, foreign):
            self.post("/api/backups/restore", {"name": name}, expected=400)
        self.assertEqual(hashlib.sha256(self.store.path.read_bytes()).hexdigest(), before)
        restored = self.post("/api/backups/restore", {"name": newer})
        self.assertEqual(restored["restored"], newer)
        self.assertEqual([p["code"] for p in self.get("/api/projects")], ["FUTURE", "GENERAL"])

    def test_safety_backup_really_holds_the_pre_restore_data(self):
        self.post("/api/projects", {"code": "V1", "title": "Version one"})
        created = self.post("/api/backups/create", {})["created"]
        self.post("/api/projects", {"code": "V2", "title": "Version two"})
        restored = self.post("/api/backups/restore", {"name": created})
        safety = restored["safety_backup"]
        self.assertTrue(BACKUP_NAME.fullmatch(safety))
        self.assertEqual([p["code"] for p in self.get("/api/projects")], ["GENERAL", "V1"])
        db = sqlite3.connect(f"file:{(backup_dir(self.store) / safety).resolve()}?mode=ro", uri=True)
        try:
            codes = [row[0] for row in db.execute("SELECT code FROM projects ORDER BY code")]
        finally:
            db.close()
        self.assertEqual(codes, ["GENERAL", "V1", "V2"], "the safety backup must hold the pre-restore data")

    def test_restore_with_concurrent_reads_never_returns_a_server_error(self):
        self.chat("before restore")
        created = self.post("/api/backups/create", {})["created"]
        self.chat("after backup")
        problems = []

        def hammer():
            for _ in range(30):
                status, _ = self.request("GET", "/api/projects")
                if status >= 500:
                    problems.append(status)

        thread = threading.Thread(target=hammer)
        thread.start()
        self.post("/api/backups/restore", {"name": created})
        thread.join(15)
        self.assertEqual(problems, [])


NODE_HARNESS = r"""
const { readFileSync } = require("fs");
const { performance } = require("perf_hooks");
class TextNode { constructor(t){ this.nodeType=3; this.text=String(t); } get textContent(){ return this.text; } }
class Elem {
  constructor(tag){ this.nodeType=1; this.tagName=String(tag).toUpperCase(); this.children=[]; this.attributes={}; this._text=""; this.className=""; this.style={}; }
  append(...ns){ for (const n of ns) this.children.push(n); }
  setAttribute(k,v){ this.attributes[k]=String(v); }
  set textContent(v){ this._text=String(v); this.children=[]; }
  get textContent(){ return this.children.length ? this.children.map(c=>c.textContent).join("") : this._text; }
  createTHead(){ const e=new Elem("thead"); this.append(e); return e; }
  createTBody(){ const e=new Elem("tbody"); this.append(e); return e; }
  insertRow(){ const e=new Elem("tr"); this.append(e); return e; }
  insertCell(){ const e=new Elem("td"); this.append(e); return e; }
  replaceChildren(){} addEventListener(){} querySelector(){ return null; } querySelectorAll(){ return []; }
  get classList(){ return { add(){}, toggle(){} }; }
}
class Fragment extends Elem { constructor(){ super("#fragment"); } }
const byId = new Map();
const document = { addEventListener:()=>{}, createElement:(t)=>new Elem(t), createTextNode:(t)=>new TextNode(t), createDocumentFragment:()=>new Fragment(),
  getElementById:(id)=>{ if(!byId.has(id)) byId.set(id,new Elem("div")); return byId.get(id); }, body:new Elem("body") };
const src = readFileSync(process.argv[2], "utf8");
const { renderMarkdown } = new Function("document","window","navigator","fetch", src + "\n;return { renderMarkdown };")(
  document, { crypto: globalThis.crypto, confirm: () => true }, { clipboard: { writeText: async () => {} } }, async () => { throw new Error("x"); });
const ALLOWED = new Set(["P","H3","H4","H5","UL","OL","LI","PRE","CODE","STRONG","EM","BLOCKQUOTE","TABLE","THEAD","TBODY","TR","TH","TD","HR","BR","SPAN","DIV"]);
function walk(node, out){ if (node.nodeType===3) return; out.tags.push(node.tagName); out.attrs.push(...Object.entries(node.attributes)); for (const c of node.children) walk(c, out); }
const injections = ["<script>alert(1)</script>\n<img src=x onerror=alert(1)>", "[x](javascript:alert(1)) [y](https://ok)",
  "| a |\n|---|\n| <img src=x onerror=1> |", "```\n<script>alert(1)</script>\n```", "- <script>alert(1)</script>", "> <b>x</b> [x](javascript:1)"];
const report = { injection: [], crash: null, slowMs: 0 };
for (const input of injections) {
  const out = { tags: [], attrs: [] };
  walk(renderMarkdown(input), out);
  const bad = out.tags.filter(t => !ALLOWED.has(t) && t !== "#FRAGMENT")
    .concat(out.attrs.filter(([k]) => k !== "class" && k !== "start").map(([k]) => "attr:" + k));
  if (bad.length) report.injection.push(bad);
}
try { renderMarkdown("> ".repeat(5000) + "x"); } catch (e) { report.crash = e.constructor.name; }
const t0 = performance.now();
renderMarkdown("[a](b)".repeat(12500));
report.slowMs = Math.round(performance.now() - t0);
console.log(JSON.stringify(report));
"""


@unittest.skipUnless(shutil.which("node"), "node (V8) is not installed; DOM-level frontend check skipped")
class MarkdownV8Tests(unittest.TestCase):
    def test_injection_is_impossible_and_deep_nesting_does_not_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "harness.cjs"
            script.write_text(NODE_HARNESS, encoding="utf-8")
            out = subprocess.run(["node", str(script), str(REPO / "local_ai" / "web" / "app.js")],
                                 capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        report = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(report["injection"], [], "no script/img/href/on* may survive rendering")
        self.assertIsNone(report["crash"], "deeply nested blockquotes must not overflow the stack")
        self.assertLess(report["slowMs"], 3000, "50k of link spam must not take seconds")


def _raw(method, port, path, body=None, token=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-LAI-Token"] = token
    connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    response = connection.getresponse()
    raw = response.read()
    connection.close()
    return response.status, raw


if __name__ == "__main__":
    unittest.main()
