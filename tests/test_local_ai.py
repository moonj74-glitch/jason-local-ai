"""Behavioral checks using only temporary data and a fake loopback model."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from local_ai.model import LocalModel, ModelUnavailable, build_context
from local_ai.server import make_server
from local_ai.storage import Store


class FakeModelHandler(BaseHTTPRequestHandler):
    observed = []
    redirect = False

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
        self.reply({"choices": [{"message": {"content": "An answer from a fake local model."}}]})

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
