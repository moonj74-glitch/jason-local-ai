"""0.1.6 workspace features: chats, regenerate, memory changes, passage search, citation check,
"what the model was told", and backup and restore.

Uses the fake llama.cpp from test_context_budget. Synthetic data only; no GPU, no real model.
"""

from base64 import b64encode
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from urllib.parse import quote

from local_ai.citations import check, split_user_message
from local_ai.model import LocalModel
from local_ai.models import SETTINGS_FILE, ModelCatalog
from local_ai.search import chunk_text, rank
from local_ai.server import make_server
from local_ai.storage import Store
from test_context_budget import FakeLlamaCpp, words


SECRET = "Zephyrine lighthouse ledger"


class Harness:
    data_folder = "data"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data = self.root / self.data_folder
        FakeLlamaCpp.reset()
        self.llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlamaCpp)
        threading.Thread(target=self.llama.serve_forever, daemon=True).start()
        self.addCleanup(self.llama.server_close)
        self.addCleanup(self.llama.shutdown)
        self.start_app()

    def start_app(self):
        self.store = Store(self.data / "local-ai.sqlite3")
        model = LocalModel(f"http://127.0.0.1:{self.llama.server_port}", timeout=5)
        app = make_server(self.store, model, 0, ModelCatalog(self.data / SETTINGS_FILE, self.root / "models"))
        threading.Thread(target=app.serve_forever, daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        self.port = app.server_port
        self.token = self.get("/api/bootstrap")["csrf_token"]

    def request(self, method, path, body=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json", "X-LAI-Token": self.token} if body is not None else {}
        connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, raw

    def get(self, path, expected=200):
        status, raw = self.request("GET", path)
        self.assertEqual(status, expected, raw[:300])
        return json.loads(raw)

    def post(self, path, body, expected=200):
        status, raw = self.request("POST", path, body)
        self.assertEqual(status, expected, raw[:300])
        return json.loads(raw)

    def chat(self, prompt, code="GENERAL", conversation=None, evidence="", expected=200):
        body = {"project_code": code, "prompt": prompt, "evidence": evidence}
        if conversation is not None:
            body["conversation_id"] = conversation
        return self.post("/api/chat", body, expected)

    def stream(self, body):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/api/chat/stream", body=json.dumps(body),
                           headers={"Content-Type": "application/json", "X-LAI-Token": self.token})
        response = connection.getresponse()
        if response.status != 200:
            result = (response.status, json.loads(response.read()))
        else:
            result = (200, [json.loads(line) for line in response])
        connection.close()
        return result

    def project(self, code="GENERAL", conversation=None):
        return self.get(f"/api/project/{code}" + (f"?conversation={conversation}" if conversation else ""))


class ChatTests(Harness, unittest.TestCase):
    def test_reading_a_project_never_writes_the_database(self):
        before = hashlib.sha256(self.store.path.read_bytes()).hexdigest()
        detail = self.project()
        self.assertEqual((detail["conversations"], detail["conversation_id"], detail["messages"]), ([], None, []))
        self.assertEqual(hashlib.sha256(self.store.path.read_bytes()).hexdigest(), before)

    def test_new_chats_are_separate_and_only_the_current_chat_is_sent(self):
        first = self.chat("About the footbridge?")
        self.assertEqual(self.project()["conversations"][0]["title"], "About the footbridge?")
        new = self.post("/api/conversations", {"project_code": "GENERAL"})
        self.assertEqual(self.post("/api/conversations", {"project_code": "GENERAL"})["id"], new["id"],
                         "an empty new chat is reused, not duplicated")
        second = self.chat("A different topic", conversation=new["id"])
        self.assertEqual(second["conversation_id"], new["id"])
        sent = [m["content"] for m in FakeLlamaCpp.chats[-1]["messages"][1:]]
        self.assertEqual(sent, ["A different topic"], "the earlier chat must not be sent")
        self.chat("Back on the footbridge", conversation=first["conversation_id"])
        sent = [m["content"] for m in FakeLlamaCpp.chats[-1]["messages"][1:]]
        self.assertEqual(sent[0], "About the footbridge?")
        detail = self.project()
        self.assertEqual(detail["conversation_id"], new["id"], "the newest chat opens by default")
        self.assertEqual([c["message_count"] for c in detail["conversations"]], [2, 4])
        self.assertEqual(len(self.project(conversation=first["conversation_id"])["messages"]), 4)

    def test_chats_from_another_project_are_refused(self):
        self.post("/api/projects", {"code": "BETA", "title": "Beta"})
        beta = self.chat("Beta question", code="BETA")["conversation_id"]
        self.chat("Into Beta's chat?", conversation=beta, expected=400)
        self.get(f"/api/project/GENERAL?conversation={beta}", expected=404)
        self.get("/api/project/GENERAL?conversation=1%20OR%201=1", expected=404)
        self.chat("String id", conversation=str(beta), code="BETA", expected=400)
        self.assertEqual(len(self.project("BETA")["messages"]), 2)

    def test_old_messages_are_gathered_into_an_earlier_chat_on_upgrade(self):
        path = self.root / "old" / "local-ai.sqlite3"
        path.parent.mkdir()
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE projects (code TEXT PRIMARY KEY, title TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
            CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL, status TEXT NOT NULL,
                                 body TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
            CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL, role TEXT NOT NULL,
                                   content TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL, name TEXT NOT NULL,
                                  body TEXT NOT NULL, text_digest TEXT NOT NULL, created_at TEXT NOT NULL);
            INSERT INTO projects VALUES ('GENERAL','General','','2026-11-01T00:00:00+00:00'), ('OLD','Old','','2026-11-01T00:00:00+00:00');
            INSERT INTO messages(project_code,role,content,created_at) VALUES
              ('OLD','user','Q1','2026-11-02T00:00:00+00:00'), ('OLD','assistant','A1','2026-11-02T00:00:01+00:00');
            INSERT INTO sources(project_code,name,body,text_digest,created_at) VALUES ('OLD','N.md','Old harbor notes','x','2026-11-02');
        """)
        db.close()
        store = Store(path)
        self.assertEqual([(c["title"], c["message_count"]) for c in store.conversations("OLD")], [("Earlier chat", 2)])
        self.assertEqual(store.conversations("GENERAL"), [])
        self.assertEqual(store.search_sources("OLD", "harbor")[0]["text"], "Old harbor notes")
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        Store(path)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before, "a second start changes nothing")


class RegenerateTests(Harness, unittest.TestCase):
    def test_regenerate_replaces_the_reply_on_screen_and_keeps_the_old_one(self):
        FakeLlamaCpp.reply_text = "First answer."
        evidence = "Source: Notes.md (saved source #1)\nThe footbridge reopened on 9 March 2031."
        conversation = self.chat("When?", evidence=evidence)["conversation_id"]
        FakeLlamaCpp.reply_text = "Second answer."
        status, events = self.stream({"project_code": "GENERAL", "conversation_id": conversation,
                                      "regenerate": True, "request_id": "regen-0001"})
        self.assertEqual((status, events[-1]["type"], events[-1]["regenerated"]), (200, "done", True))
        sent = FakeLlamaCpp.chats[-1]["messages"]
        self.assertEqual(len(sent), 2, "the reply being replaced is not sent back to the model")
        self.assertIn("When?", sent[-1]["content"])
        self.assertIn("9 March 2031", sent[-1]["content"], "the original excerpt is sent again")
        shown = [m["content"] for m in self.project()["messages"]]
        self.assertEqual(shown, ["When?" + "\n\n[Supplied evidence]\n" + evidence, "Second answer."])
        exported = next(p for p in self.get("/api/export")["projects"] if p["code"] == "GENERAL")["messages"]
        self.assertEqual([(m["content"], m["hidden"]) for m in exported][1:], [("First answer.", 1), ("Second answer.", 0)])
        FakeLlamaCpp.reply_text = "Third answer."
        self.post("/api/chat", {"project_code": "GENERAL", "conversation_id": conversation, "regenerate": True})
        self.assertEqual([m["content"] for m in self.project()["messages"]][-1], "Third answer.")
        self.chat("Follow-up?", conversation=conversation)
        history = [m["content"] for m in FakeLlamaCpp.chats[-1]["messages"][1:-1]]
        self.assertNotIn("First answer.", history)
        self.assertNotIn("Second answer.", history)
        self.assertIn("Third answer.", history)

    def test_regenerate_needs_a_reply_and_an_empty_stop_changes_nothing(self):
        self.post("/api/chat", {"project_code": "GENERAL", "regenerate": True}, expected=400)
        conversation = self.chat("Hello")["conversation_id"]
        FakeLlamaCpp.first_delay = 5
        result = {}

        def run():
            result["value"] = self.stream({"project_code": "GENERAL", "conversation_id": conversation,
                                           "regenerate": True, "request_id": "regen-stop-1"})

        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 5
        while len(FakeLlamaCpp.chats) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.post("/api/chat/stop", {"request_id": "regen-stop-1"})
        thread.join(5)
        self.assertEqual(result["value"][1][-1]["answer"], "")
        self.assertEqual([m["content"] for m in self.project()["messages"]], ["Hello", "A synthetic reply."])

    def test_a_stale_regenerate_does_not_replace_a_newer_reply(self):
        conversation = self.chat("One")["conversation_id"]
        old_reply = self.project()["messages"][-1]["id"]
        self.chat("Two", conversation=conversation)
        with self.assertRaisesRegex(ValueError, "chat changed"):
            self.store.replace_last_reply("GENERAL", conversation, old_reply, "Late reply")
        self.assertEqual(len(self.project()["messages"]), 4)


class LedgerChangeTests(Harness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.post("/api/projects", {"code": "BOOK", "title": "Book"})
        self.entry = self.post("/api/ledger", {"project_code": "BOOK", "status": "proposed",
                                               "body": "Use the café scene", "source": "Plan.md"})

    def update(self, expected=200, **fields):
        body = {"project_code": "BOOK", "id": self.entry["id"], "status": "proposed",
                "body": "Use the café scene", "reference": "", **fields}
        return self.post("/api/ledger/update", body, expected)

    def test_accepting_a_proposal_needs_a_reference_and_keeps_history(self):
        self.chat("Before", code="BOOK")
        self.assertNotIn("café scene", FakeLlamaCpp.chats[-1]["messages"][0]["content"])
        error = self.update(400, status="accepted")
        self.assertIn("reference", error["error"])
        changed = self.update(status="accepted", reference="Jason, 2026-11-13")
        self.assertEqual((changed["status"], changed["source"]), ("accepted", "Plan.md; Jason, 2026-11-13"))
        self.chat("After", code="BOOK")
        self.assertIn("ACCEPTED | source: Plan.md; Jason, 2026-11-13 | Use the café scene",
                      FakeLlamaCpp.chats[-1]["messages"][0]["content"])
        self.update(status="superseded", reference="Replaced by the harbor scene")
        self.chat("Later", code="BOOK")
        self.assertNotIn("café scene", FakeLlamaCpp.chats[-1]["messages"][0]["content"])
        history = self.project("BOOK")["ledger_changes"]
        self.assertEqual([(h["from_status"], h["to_status"]) for h in history],
                         [("proposed", "accepted"), ("accepted", "superseded")])
        self.assertEqual(history[0]["reference"], "Jason, 2026-11-13")
        exported = next(p for p in self.get("/api/export")["projects"] if p["code"] == "BOOK")
        self.assertEqual(len(exported["ledger_changes"]), 2)

    def test_rewording_keeps_the_old_wording(self):
        self.update(body="Use the harbor scene")
        detail = self.project("BOOK")
        self.assertEqual(detail["ledger"][0]["body"], "Use the harbor scene")
        self.assertEqual(detail["ledger_changes"][0]["from_body"], "Use the café scene")
        self.update(400, body="Use the harbor scene")       # nothing changed

    def test_records_cannot_be_changed_across_projects_or_with_bad_fields(self):
        self.post("/api/projects", {"code": "GAME", "title": "Game"})
        self.post("/api/ledger/update", {"project_code": "GAME", "id": self.entry["id"], "status": "superseded",
                                         "body": "x", "reference": "r"}, 400)
        for bad in ({"id": True}, {"id": str(self.entry["id"])}, {"status": "approved"}, {"body": ""}, {"body": ["x"]}):
            self.update(400, **bad)
        self.assertEqual(self.project("BOOK")["ledger"][0]["status"], "proposed")
        self.assertEqual(self.project("BOOK")["ledger_changes"], [])


class SearchTests(Harness, unittest.TestCase):
    def upload(self, code, name, text):
        return self.post("/api/sources", {"project_code": code, "name": name,
                                          "file_base64": b64encode(text.encode("utf-8")).decode()})

    def test_search_finds_the_right_passage_in_this_project_only(self):
        self.post("/api/projects", {"code": "ALPHA", "title": "Alpha"})
        self.post("/api/projects", {"code": "BETA", "title": "Beta"})
        filler = "\n\n".join(f"Paragraph {n}. " + words(60, f"filler{n % 7}") for n in range(30))
        body = filler + "\n\nThe Willow Street footbridge reopened on 9 March 2031 after the council vote.\n\n" + filler
        saved = self.upload("ALPHA", "Harbor.md", body)
        self.upload("BETA", "Secret.md", f"{SECRET}: the footbridge plans are confidential.")
        results = self.post("/api/sources/search", {"project_code": "ALPHA", "query": "When did the footbridge reopen?"})["results"]
        self.assertEqual(results[0]["source_id"], saved["id"])
        self.assertIn("reopened on 9 March 2031", results[0]["text"])
        self.assertEqual(results[0]["matched"], ["footbridge", "reopen"], "word endings match: reopen ~ reopened")
        for result in results:
            self.assertEqual(result["name"], "Harbor.md", "another project's source was searched")
            self.assertEqual(body[result["start"]:result["end"]], result["text"], "passages are exact excerpts")
        beta = self.post("/api/sources/search", {"project_code": "BETA", "query": "footbridge"})["results"]
        self.assertEqual([r["name"] for r in beta], ["Secret.md"])
        self.assertEqual(self.post("/api/sources/search", {"project_code": "ALPHA", "query": "Zephyrine"})["results"], [])
        self.post("/api/sources/search", {"project_code": "ALPHA", "query": "  "}, 400)
        self.post("/api/sources/search", {"project_code": "NOPE", "query": "x"}, 400)
        self.assertEqual(FakeLlamaCpp.chats, [], "searching never sends anything to the model")

    def test_accents_and_duplicates(self):
        self.upload("GENERAL", "Notes.md", "Meet at the Café Lumière at noon.")
        self.upload("GENERAL", "Notes.md", "Meet at the Café Lumière at noon.")      # same file again
        results = self.post("/api/sources/search", {"project_code": "GENERAL", "query": "cafe lumiere"})["results"]
        self.assertEqual(len(results), 1)

    def test_chunking_covers_long_text_in_bounded_passages(self):
        text = ("A sentence about the harbor. " * 400).strip()
        chunks = chunk_text(text)
        self.assertGreater(len(chunks), 5)
        self.assertTrue(all(end - start <= 1500 for start, end in chunks))
        self.assertEqual(chunks[0][0], 0)
        self.assertEqual(chunks[-1][1], len(text))
        self.assertEqual(rank("harbor", []), [])
        self.assertEqual(rank("the and of", [{"text": "the and of"}]), [], "common words alone match nothing")


class CitationTests(Harness, unittest.TestCase):
    EVIDENCE = ("Source: Gazette (saved source #4)\nThe Willow Street footbridge reopened on 9 March 2031 "
                "after repairs costing $412,000. The town council voted 5-2 to approve the funding.")

    def test_check_rules(self):
        found = check('It says “the Willow Street footbridge reopened on 9 March 2031”, per saved source #4.', self.EVIDENCE)
        self.assertEqual(found["status"], "ok")
        self.assertIn("1 of 1 quotation found", found["summary"])
        made_up = check('The article says "the bridge was closed for good in 2030" (saved source #9).', self.EVIDENCE)
        self.assertEqual(made_up["status"], "warning")
        self.assertEqual([q["found"] for q in made_up["quotes"]], [False])
        self.assertIn("#9", made_up["summary"])
        gap = check('"The Willow Street footbridge reopened … the town council voted 5–2"', self.EVIDENCE)
        self.assertEqual(gap["status"], "ok", "an ellipsis joins parts that appear in order")
        self.assertEqual(check("No quotes here at all.", self.EVIDENCE)["status"], "none")
        self.assertEqual(check('The "old" bridge on Willow Street was called "new" by residents.', self.EVIDENCE)["status"], "none")
        self.assertEqual(check('He said "this is quoted text here" today.', "")["status"], "unchecked")
        self.assertEqual(split_user_message("Q\n\n[Supplied evidence]\nE"), ("Q", "E"))
        self.assertEqual(split_user_message("Just a question"), ("Just a question", ""))

    def test_replies_carry_their_check(self):
        FakeLlamaCpp.reply_text = ('It reports "the town council voted 5-2 to approve the funding" and '
                                   '"the bridge was entirely free to build".')
        result = self.chat("What was the vote?", evidence=self.EVIDENCE)
        self.assertEqual(result["citation_check"]["status"], "warning")
        reply = self.project()["messages"][-1]
        self.assertEqual(reply["citation_check"]["quotes"],
                         [{"text": "the town council voted 5-2 to approve the funding", "found": True},
                          {"text": "the bridge was entirely free to build", "found": False}])
        self.assertNotIn("citation_check", self.project()["messages"][0])

    def test_evidence_containing_the_marker_line_is_kept_whole(self):
        evidence = "Pasted from an earlier chat:\n\n[Supplied evidence]\nThe town council voted 5-2 to approve the funding."
        FakeLlamaCpp.reply_text = 'It says "the town council voted 5-2 to approve the funding".'
        self.chat("What was the vote?", evidence=evidence)
        self.assertEqual(self.project()["messages"][-1]["citation_check"]["status"], "ok")
        self.post("/api/chat", {"project_code": "GENERAL", "regenerate": True})
        sent = FakeLlamaCpp.chats[-1]["messages"][-1]["content"]
        self.assertIn("What was the vote?", sent)
        self.assertIn(evidence, sent, "regenerate must resend the whole excerpt, marker line included")
        self.assertEqual(self.project()["conversations"][0]["title"], "What was the vote?")
        # A message saved before 0.1.7 has no separate evidence and is still split at the marker.
        with self.store.connection() as db:
            db.execute("UPDATE messages SET evidence=NULL")
        self.assertEqual(self.project()["messages"][-1]["citation_check"]["status"], "ok")


class ContextViewTests(Harness, unittest.TestCase):
    def test_preview_sends_nothing_and_last_shows_exactly_what_was_sent(self):
        self.post("/api/instructions", {"project_code": "GENERAL", "instructions": "Synthetic house rule"})
        preview = self.post("/api/context/preview", {"project_code": "GENERAL", "prompt": "Hello there",
                                                     "evidence": "Source: X\nSynthetic excerpt"})
        self.assertEqual(FakeLlamaCpp.chats, [])
        self.assertEqual([m["role"] for m in preview["messages"]], ["system", "user"])
        self.assertIn("Synthetic house rule", preview["messages"][0]["content"])
        self.assertIn("Synthetic excerpt", preview["messages"][1]["content"])
        self.assertTrue(preview["context_known"])
        self.assertEqual(preview["context_tokens"], 4096)
        conversation = self.chat("Hello there")["conversation_id"]
        last = self.get(f"/api/context/last?project=GENERAL&conversation={conversation}")
        self.assertEqual(last["messages"], FakeLlamaCpp.chats[-1]["messages"])
        self.assertEqual(last["max_tokens"], FakeLlamaCpp.chats[-1]["max_tokens"])
        self.get("/api/context/last?project=GENERAL&conversation=999", expected=404)
        self.post("/api/context/preview", {"project_code": "GENERAL", "prompt": ""}, 400)
        FakeLlamaCpp.n_ctx = 2048
        error = self.post("/api/context/preview", {"project_code": "GENERAL", "prompt": "Long",
                                                   "evidence": words(1900, "tok")}, 400)
        self.assertIn("too long", error["error"])

    def test_what_was_sent_is_not_saved_to_disk(self):
        conversation = self.chat("Remember nothing")["conversation_id"]
        system = FakeLlamaCpp.chats[-1]["messages"][0]["content"]
        self.assertNotIn(system.encode(), self.store.path.read_bytes())
        self.start_app()
        self.get(f"/api/context/last?project=GENERAL&conversation={conversation}", expected=404)

    def test_preview_works_with_no_model_running(self):
        self.llama.shutdown()
        self.llama.server_close()
        preview = self.post("/api/context/preview", {"project_code": "GENERAL", "prompt": "Offline?"})
        self.assertFalse(preview["context_known"])
        self.assertEqual(preview["model"], "")


class BackupTests(Harness, unittest.TestCase):
    def test_backup_change_restore_and_undo(self):
        self.post("/api/projects", {"code": "BOOK", "title": "Book"})
        self.post("/api/ledger", {"project_code": "BOOK", "status": "accepted", "body": "Keep chapter one", "source": "Jason"})
        self.chat("Original question", code="BOOK")
        created = self.post("/api/backups/create", {})
        listed = created["backups"]
        self.assertEqual(len(listed), 1)
        self.assertEqual((listed[0]["projects"], listed[0]["messages"], listed[0]["problem"]), (2, 2, ""))
        status, raw = self.request("GET", "/api/backups/download?name=" + quote(created["created"]))
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"SQLite format 3\x00"))
        self.post("/api/projects", {"code": "NEW", "title": "Made after the backup"})
        self.chat("Later question", code="BOOK")
        restored = self.post("/api/backups/restore", {"name": created["created"]})
        self.assertIn("before restore", restored["safety_backup"])
        self.assertEqual(restored["backups"][0]["name"], restored["safety_backup"], "the newest backup is listed first")
        self.assertEqual([p["code"] for p in self.get("/api/projects")], ["BOOK", "GENERAL"])
        self.assertEqual(len(self.project("BOOK")["messages"]), 2)
        self.chat("Works after restore", code="BOOK")
        self.post("/api/backups/restore", {"name": restored["safety_backup"]})
        self.assertIn("NEW", [p["code"] for p in self.get("/api/projects")], "the restore can be undone")

    def test_bad_names_and_damaged_files_are_refused_without_changes(self):
        self.chat("Keep me")
        for name in ("../local-ai.sqlite3", "LAI BACKUP 2026-11-13 120000.sqlite3", "", None, ["x"]):
            self.post("/api/backups/restore", {"name": name}, 400)
        folder = self.data / "backups"
        folder.mkdir(exist_ok=True)
        (folder / "LAI BACKUP 2026-11-13 120000.sqlite3").write_bytes(b"not a database" * 100)
        listed = self.get("/api/backups")["backups"]
        self.assertTrue(listed[0]["problem"])
        error = self.post("/api/backups/restore", {"name": "LAI BACKUP 2026-11-13 120000.sqlite3"}, 400)
        self.assertTrue(error["error"])
        self.assertEqual(len(self.project()["messages"]), 2)
        self.get("/api/backups/download?name=..%2Flocal-ai.sqlite3", expected=404)

    def test_an_older_backup_is_upgraded_when_restored(self):
        folder = self.data / "backups"
        folder.mkdir()
        db = sqlite3.connect(folder / "LAI BACKUP 2026-11-01 090000.sqlite3")
        db.executescript("""
            CREATE TABLE projects (code TEXT PRIMARY KEY, title TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
            CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL, status TEXT NOT NULL,
                                 body TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
            CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL, role TEXT NOT NULL,
                                   content TEXT NOT NULL, created_at TEXT NOT NULL);
            INSERT INTO projects VALUES ('GENERAL','General','','2026-11-01T00:00:00+00:00');
            INSERT INTO messages(project_code,role,content,created_at) VALUES ('GENERAL','user','Old Q','2026-11-01'),
                                                                          ('GENERAL','assistant','Old A','2026-11-01');
        """)
        db.close()
        self.post("/api/backups/restore", {"name": "LAI BACKUP 2026-11-01 090000.sqlite3"})
        detail = self.project()
        self.assertEqual([m["content"] for m in detail["messages"]], ["Old Q", "Old A"])
        self.assertEqual(detail["conversations"][0]["title"], "Earlier chat")
        self.chat("New after restore", conversation=detail["conversation_id"])

    def test_restore_waits_for_a_reply_in_progress(self):
        FakeLlamaCpp.reply_text = words(200)
        FakeLlamaCpp.chunk_delay = 0.02
        name = self.post("/api/backups/create", {})["created"]
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/api/chat/stream", body=json.dumps(
            {"project_code": "GENERAL", "prompt": "Long", "request_id": "restore-wait-1"}),
            headers={"Content-Type": "application/json", "X-LAI-Token": self.token})
        response = connection.getresponse()
        response.readline()
        error = self.post("/api/backups/restore", {"name": name}, 400)
        self.assertIn("Wait for the current reply", error["error"])
        self.post("/api/chat/stop", {"request_id": "restore-wait-1"})
        list(response)
        connection.close()



class SwitchStatusOrderTests(unittest.TestCase):
    def test_switch_state_is_read_before_the_settings(self):
        """Otherwise a switch that finishes mid-request shows the new model with the old settings, for good."""
        from unittest import mock
        from local_ai.server import model_status
        calls = []
        runner = mock.Mock(available=lambda: True, status=lambda: calls.append("switch") or {"state": "ready"})
        model = mock.Mock(describe=lambda: calls.append("model") or {"ok": False, "id": "", "error": "x"})
        catalog = mock.Mock(status=lambda *_args: calls.append("settings") or {})
        self.assertEqual(model_status(catalog, model, runner)["switch"], {"state": "ready"})
        self.assertEqual(calls, ["switch", "model", "settings"])


if __name__ == "__main__":
    unittest.main()
