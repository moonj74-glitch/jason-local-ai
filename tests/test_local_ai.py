"""Behavioral checks using only temporary data and a fake loopback model."""

from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from zipfile import ZipFile

from local_ai.documents import docx_text
from local_ai.model import LocalModel, ModelUnavailable, build_context
from local_ai.server import make_server
from local_ai.storage import Store


class FakeModelHandler(BaseHTTPRequestHandler):
    observed = []
    redirect = False
    completion = None

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.redirect:
            self.send_response(302)
            self.send_header("Location", "https://unapproved.example/receive")
            self.end_headers()
            return
        self.reply({"data": [{"id": "local-test-model"}]})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.observed.append(data)
        choice = self.completion or {"message": {"content": "An answer from a fake local model."}}
        self.reply({"choices": [choice]})

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class LocalAiTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = Store(Path(self.folder.name) / "private.sqlite3")
        FakeModelHandler.observed = []
        FakeModelHandler.redirect = False
        FakeModelHandler.completion = None
        self.fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeModelHandler)
        self.addCleanup(self.fake.server_close)
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        self.addCleanup(self.fake.shutdown)
        self.model = LocalModel(f"http://127.0.0.1:{self.fake.server_port}", timeout=2)
        self.app = make_server(self.store, self.model, 0)
        self.addCleanup(self.app.server_close)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.addCleanup(self.app.shutdown)
        self.root = f"http://127.0.0.1:{self.app.server_port}"
        self.token = self.request("/api/bootstrap")["csrf_token"]

    def request(self, path, body=None, origin=None, token=None, expected=200):
        request = urllib.request.Request(self.root + path, method="POST" if body is not None else "GET")
        if body is not None:
            request.data = json.dumps(body).encode()
            request.add_header("Content-Type", "application/json")
            request.add_header("X-LAI-Token", self.token if token is None else token)
            if origin is not None:
                request.add_header("Origin", origin)
        try:
            response = urllib.request.urlopen(request, timeout=3)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, expected)
            return json.loads(response.read())

    def test_project_boundaries_and_held_records(self):
        self.request("/api/projects", {"code": "HCDD", "title": "Doctrine"})
        self.request("/api/projects", {"code": "BTS", "title": "Before the Story"})
        self.request("/api/ledger", {"project_code": "HCDD", "status": "held", "body": "Do not revise Chapter 7", "source": "Jason approval log"})
        self.request("/api/ledger", {"project_code": "HCDD", "status": "proposed", "body": "Rewrite everything", "source": "An AI suggestion"})
        self.request("/api/ledger", {"project_code": "BTS", "status": "accepted", "body": "Use accepted Mv4", "source": "Author instruction"})

        result = self.request("/api/chat", {"project_code": "HCDD", "prompt": "What is held?", "evidence": "source-1: sample"})
        self.assertEqual(result["answer"], "An answer from a fake local model.")
        system = FakeModelHandler.observed[-1]["messages"][0]["content"]
        self.assertIn("Do not revise Chapter 7", system)
        self.assertNotIn("Rewrite everything", system)
        self.assertNotIn("Use accepted Mv4", system)
        self.assertIn("source-1: sample", FakeModelHandler.observed[-1]["messages"][-1]["content"])
        self.assertEqual(len(self.request("/api/project/BTS")["messages"]), 0)
        self.assertEqual(len(self.request("/api/project/HCDD")["messages"]), 2)

    def test_hold_requires_traceable_source(self):
        self.request("/api/projects", {"code": "TEST", "title": "Test"})
        bad = self.request("/api/ledger", {"project_code": "TEST", "status": "held", "body": "Do not proceed", "source": ""}, expected=400)
        self.assertIn("source", bad["error"])
        self.assertEqual(self.request("/api/project/TEST")["ledger"], [])

    def test_cross_site_write_and_missing_token_rejected(self):
        rejected = self.request("/api/projects", {"code": "ATTACK", "title": "Attack"}, origin="https://other.example", expected=403)
        self.assertIn("Untrusted", rejected["error"])
        rejected = self.request("/api/projects", {"code": "ATTACK", "title": "Attack"}, token="wrong-token", expected=403)
        self.assertIn("Untrusted", rejected["error"])
        self.assertIsNone(self.store.project("ATTACK"))

    def test_malformed_json_field_types_return_client_errors(self):
        rejected = self.request("/api/projects", {"code": "NOPE", "title": ["not", "a", "title"]}, expected=400)
        self.assertIn("text", rejected["error"])
        rejected = self.request("/api/ledger", {"project_code": "GENERAL", "status": "proposed", "body": ["list"], "source": ""}, expected=400)
        self.assertIn("text", rejected["error"])

    def test_local_frontend_and_defensive_headers_are_served(self):
        with urllib.request.urlopen(self.root + "/", timeout=3) as response:
            html = response.read().decode()
            csp = response.headers["Content-Security-Policy"]
        self.assertIn("Jason Local AI", html)
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("https://", html)

    def test_invalid_model_urls_and_redirect_are_rejected(self):
        for address in ["https://api.example.com", "http://localhost:8080", "http://127.0.0.1:8080/other", "http://0.0.0.0:8080"]:
            with self.subTest(address=address), self.assertRaises(ValueError):
                LocalModel(address)
        FakeModelHandler.redirect = True
        with self.assertRaisesRegex(ModelUnavailable, "redirect"):
            self.model.model_id()

    def test_missing_local_backend_does_not_save_fake_response(self):
        self.request("/api/projects", {"code": "OFFLINE", "title": "Offline"})
        self.fake.shutdown()
        result = self.request("/api/chat", {"project_code": "OFFLINE", "prompt": "Test offline failure"}, expected=503)
        self.assertIn("No cloud fallback", result["error"])
        self.assertEqual(self.request("/api/project/OFFLINE")["messages"], [])

    def test_empty_reply_fails_without_saving_an_exchange(self):
        for message in ({"content": "  \n"}, {"content": None}, {"reasoning_content": "Synthetic reasoning"}):
            with self.subTest(message=message):
                FakeModelHandler.completion = {"message": message, "finish_reason": "length"}
                result = self.request("/api/chat", {"project_code": "GENERAL", "prompt": "Answer briefly"}, expected=503)
                self.assertIn("output limit", result["error"])
                self.assertEqual(self.request("/api/project/GENERAL")["messages"], [])

    def test_old_empty_exchange_stays_saved_but_is_excluded_from_context(self):
        self.store.save_exchange("GENERAL", "Failed old question", "")
        self.store.save_exchange("GENERAL", "Answered old question", "An old answer")
        self.request("/api/chat", {"project_code": "GENERAL", "prompt": "New question"})
        context = FakeModelHandler.observed[-1]["messages"][1:]
        self.assertEqual([message["content"] for message in context],
                         ["Answered old question", "An old answer", "New question"])
        self.assertEqual(len(self.request("/api/project/GENERAL")["messages"]), 6)

    def test_saved_document_is_local_reusable_and_separate_from_memory(self):
        self.request("/api/projects", {"code": "BOOK", "title": "Book"})
        self.request("/api/projects", {"code": "GAME", "title": "Game"})
        payload = {"project_code": "BOOK", "name": "Notes.md",
                   "file_base64": b64encode("Keep the café scene.\n".encode()).decode()}
        saved = self.request("/api/sources", payload)
        self.assertEqual(self.request("/api/sources", payload)["id"], saved["id"])
        self.assertEqual(self.request("/api/project/BOOK")["sources"], [saved])
        self.assertNotIn("body", saved)
        self.assertEqual(self.request("/api/project/GAME")["sources"], [])
        self.request(f"/api/project/GAME/source/{saved['id']}", expected=404)
        path = f"/api/project/BOOK/source/{saved['id']}"
        source = self.request(path)
        self.assertEqual(source["body"], "Keep the café scene.\n")
        self.assertEqual(Store(self.store.path).source("BOOK", str(saved["id"])), source)
        self.assertEqual(self.request("/api/project/BOOK")["ledger"], [])
        self.assertEqual(FakeModelHandler.observed, [])
        self.request("/api/chat", {"project_code": "BOOK", "prompt": "What should I keep?"})
        self.assertNotIn("café", json.dumps(FakeModelHandler.observed[-1], ensure_ascii=False))
        self.request("/api/ledger", {"project_code": "BOOK", "status": "accepted",
                                     "body": source["body"], "source": "Notes.md"})
        self.request("/api/chat", {"project_code": "BOOK", "prompt": "What was accepted?"})
        self.assertIn("Keep the café scene.", FakeModelHandler.observed[-1]["messages"][0]["content"])
        book = next(project for project in self.request("/api/export")["projects"] if project["code"] == "BOOK")
        self.assertEqual(book["sources"], [source])

    def test_word_text_import_and_invalid_upload(self):
        document = BytesIO()
        with ZipFile(document, "w") as archive:
            archive.writestr("word/document.xml", '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                <w:body><w:p><w:r><w:t>First</w:t><w:tab/><w:t>line</w:t></w:r></w:p>
                <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Table text</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body>
                </w:document>''')
        payload = {"project_code": "GENERAL", "name": "Book.docx",
                   "file_base64": b64encode(document.getvalue()).decode()}
        self.request("/api/sources", payload, token="wrong", expected=403)
        self.request("/api/sources", {**payload, "file_base64": "broken!"}, expected=400)
        self.request("/api/sources", {**payload, "file_base64": b64encode(b"not Word").decode()}, expected=400)
        self.request("/api/sources", {**payload, "name": "../Book.docx"}, expected=400)
        self.assertEqual(self.request("/api/project/GENERAL")["sources"], [])
        saved = self.request("/api/sources", payload)
        self.assertEqual(self.request(f"/api/project/GENERAL/source/{saved['id']}")["body"],
                         "First\tline\nTable text")

    def test_a_non_breaking_hyphen_in_word_stays_a_hyphen(self):
        document = BytesIO()
        with ZipFile(document, "w") as archive:
            archive.writestr("word/document.xml", '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                <w:body><w:p><w:r><w:t>twenty</w:t><w:noBreakHyphen/><w:t>one</w:t></w:r></w:p></w:body></w:document>''')
        saved = self.request("/api/sources", {"project_code": "GENERAL", "name": "Book.docx",
                                              "file_base64": b64encode(document.getvalue()).decode()})
        self.assertEqual(self.request(f"/api/project/GENERAL/source/{saved['id']}")["body"], "twenty-one")

    def test_a_text_box_and_a_moved_passage_are_read_once_and_in_place(self):
        box = "<w:txbxContent><w:p><w:r><w:t>Boxed.</w:t></w:r></w:p></w:txbxContent>"
        document = BytesIO()
        with ZipFile(document, "w") as archive:
            archive.writestr("word/document.xml", f'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><w:body>
                <w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr><w:r><w:t>Before</w:t></w:r>
                <w:r><mc:AlternateContent><mc:Choice>{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback></mc:AlternateContent></w:r>
                <w:r><w:t> and after.</w:t></w:r></w:p>
                <w:p><w:moveFrom><w:r><w:t>Moved.</w:t></w:r></w:moveFrom><w:ins><w:r><w:t>New.</w:t></w:r></w:ins></w:p>
                <w:p><w:moveTo><w:r><w:t>Moved.</w:t></w:r></w:moveTo></w:p></w:body></w:document>''')
        self.assertEqual(docx_text(document.getvalue()), "Before and after.\nBoxed.\nNew.\nMoved.")

    def test_the_longest_instructions_can_be_saved_in_any_script(self):
        text = "\u1230" * 12000       # Ethiopic: three bytes a letter
        request = urllib.request.Request(self.root + "/api/instructions", method="POST", headers={
            "Content-Type": "application/json", "X-LAI-Token": self.token},
            data=json.dumps({"project_code": "GENERAL", "instructions": text}, ensure_ascii=False).encode())
        with urllib.request.urlopen(request, timeout=3) as response:
            self.assertEqual(json.loads(response.read())["instructions"], text)

    def test_export_contains_local_project_records_and_messages(self):
        self.store.create_project("LYRICS", "Lyrics")
        self.store.add_entry("LYRICS", "accepted", "Keep this line", "Jason, test instruction")
        self.store.save_exchange("LYRICS", "My prompt", "Local answer")
        output = self.request("/api/export")
        self.assertEqual(output["format"], "jason-local-ai-v1")
        lyrics = next(p for p in output["projects"] if p["code"] == "LYRICS")
        self.assertEqual(lyrics["ledger"][0]["body"], "Keep this line")
        self.assertEqual(len(lyrics["messages"]), 2)

    def test_context_contains_only_selected_authoritative_memory(self):
        project = {"code": "ABC", "title": "Test", "instructions": "Cite carefully"}
        entries = [
            {"status": "proposed", "body": "Suggested", "source": "reviewer"},
            {"status": "held", "body": "Hold this", "source": "Jason"},
            {"status": "accepted", "body": "Keep sentence", "source": "Jason"},
        ]
        messages = build_context(project, entries, [], "Question?", "Source A: Evidence")
        self.assertIn("Hold this", messages[0]["content"])
        self.assertIn("Keep sentence", messages[0]["content"])
        self.assertNotIn("Suggested", messages[0]["content"])
        self.assertIn("Source A: Evidence", messages[-1]["content"])


if __name__ == "__main__":
    unittest.main()
