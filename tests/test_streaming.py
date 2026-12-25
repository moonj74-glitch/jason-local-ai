"""Streamed replies, the Stop button's route, and the rules around switching models mid-session.

Uses the fake llama.cpp from test_context_budget, which streams one word at a time.
No GPU, no real model, synthetic text only.
"""

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from local_ai.model import LocalModel
from local_ai.models import SETTINGS_FILE, ModelCatalog
from local_ai.server import make_server
from local_ai.storage import Store
from test_context_budget import FakeLlamaCpp, words


class StubRunner:
    """Stands in for the launcher's ModelRunner."""

    def __init__(self):
        self.switching = False
        self.requests = []

    def available(self):
        return True

    def status(self):
        return {"state": "switching" if self.switching else "idle", "target": "", "message": "", "at": ""}

    def request_switch(self, name):
        self.requests.append(name)


class RedirectTarget(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *_args):
        pass

    def do_POST(self):
        RedirectTarget.hits += 1
        self.send_response(200)
        self.end_headers()


class StreamingHarness:
    """The app in front of the fake llama.cpp, with helpers to read a streamed reply."""

    runner = None

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        FakeLlamaCpp.reset()
        self.llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlamaCpp)
        threading.Thread(target=self.llama.serve_forever, daemon=True).start()
        self.addCleanup(self.llama.server_close)
        self.addCleanup(self.llama.shutdown)
        self.store = Store(self.root / "data" / "local-ai.sqlite3")
        self.model = LocalModel(f"http://127.0.0.1:{self.llama.server_port}", timeout=5)
        catalog = ModelCatalog(self.root / "data" / SETTINGS_FILE, self.root / "models")
        self.runner = self.make_runner()
        self.app = make_server(self.store, self.model, 0, catalog, self.runner)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)
        self.port = self.app.server_port
        self.token = self.call("GET", "/api/bootstrap")[1]["csrf_token"]
        self.next_id = 0

    def make_runner(self):
        return None

    def call(self, method, path, body=None, token=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json", "X-LAI-Token": self.token if token is None else token} if body is not None else {}
        connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = connection.getresponse()
        data = json.loads(response.read())
        connection.close()
        return response.status, data

    def open_stream(self, prompt="Hello", evidence="", request_id=None, token=None):
        """Start a streamed chat. Returns (connection, response, request id)."""
        if request_id is None:
            self.next_id += 1
            request_id = f"request-{self.next_id:04d}"
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/api/chat/stream", body=json.dumps(
            {"project_code": "GENERAL", "prompt": prompt, "evidence": evidence, "request_id": request_id}),
            headers={"Content-Type": "application/json", "X-LAI-Token": self.token if token is None else token})
        return connection, connection.getresponse(), request_id

    @staticmethod
    def events(response, limit=None):
        found = []
        for line in response:
            found.append(json.loads(line))
            if limit and len(found) >= limit:
                break
        return found

    def stream(self, prompt="Hello", evidence=""):
        connection, response, _request_id = self.open_stream(prompt, evidence)
        try:
            if response.status != 200:
                return response.status, json.loads(response.read())
            return 200, self.events(response)
        finally:
            connection.close()

    def saved(self):
        return self.call("GET", "/api/project/GENERAL")[1]["messages"]

    def wait_for(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.05)
        return False



class StreamingTests(StreamingHarness, unittest.TestCase):
    def test_a_reply_arrives_in_pieces_and_is_saved_once(self):
        FakeLlamaCpp.reply_text = "The footbridge reopened on 9 March 2031 after repairs."
        connection, response, _request_id = self.open_stream("When did it reopen?")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "application/x-ndjson; charset=utf-8")
        self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy"))
        events = self.events(response)
        connection.close()
        pieces = [event["text"] for event in events if event["type"] == "delta"]
        self.assertEqual(len(pieces), 9, "one piece per word")
        done = events[-1]
        self.assertEqual(done["type"], "done")
        self.assertEqual("".join(pieces), done["answer"])
        self.assertEqual((done["stopped"], done["truncated"], done["tokens_per_second"]), (False, False, 51.3))
        self.assertTrue(FakeLlamaCpp.chats[-1]["stream"])
        messages = self.saved()
        self.assertEqual([m["content"] for m in messages], ["When did it reopen?", FakeLlamaCpp.reply_text])

    def test_stop_ends_the_reply_and_keeps_what_had_arrived(self):
        FakeLlamaCpp.reply_text = words(200)
        FakeLlamaCpp.chunk_delay = 0.02
        connection, response, request_id = self.open_stream()
        first = self.events(response, limit=3)
        self.assertEqual({event["type"] for event in first}, {"delta"})
        self.assertEqual(self.call("POST", "/api/chat/stop", {"request_id": request_id}), (200, {"stopped": True}))
        rest = self.events(response)
        connection.close()
        done = rest[-1]
        self.assertEqual((done["type"], done["stopped"]), ("done", True))
        arrived = len(done["answer"].split())
        self.assertTrue(3 <= arrived < 200, arrived)
        self.assertTrue(self.wait_for(lambda: FakeLlamaCpp.aborted), "the model must be told to stop generating")
        self.assertEqual(self.saved()[-1]["content"], done["answer"])
        self.assertEqual(self.call("POST", "/api/chat/stop", {"request_id": request_id}), (200, {"stopped": False}))

    def test_stop_before_any_text_saves_nothing_and_does_not_wait(self):
        FakeLlamaCpp.first_delay = 5
        started = time.monotonic()
        connection, response_holder, request_id = None, {}, "request-early-stop"

        def run():
            nonlocal connection
            connection, response, _id = self.open_stream(request_id=request_id)
            response_holder["status"] = response.status
            response_holder["events"] = self.events(response)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(self.wait_for(lambda: FakeLlamaCpp.chats), "the request must reach the model first")
        self.call("POST", "/api/chat/stop", {"request_id": request_id})
        thread.join(5)
        connection.close()
        self.assertLess(time.monotonic() - started, 4, "Stop must not wait for the model")
        done = response_holder["events"][-1]
        self.assertEqual((done["type"], done["stopped"], done["answer"]), ("done", True, ""))
        self.assertEqual(self.saved(), [])

    def test_the_browser_going_away_stops_the_model_and_keeps_the_partial_reply(self):
        FakeLlamaCpp.reply_text = words(200)
        FakeLlamaCpp.chunk_delay = 0.02
        connection, response, _request_id = self.open_stream()
        self.events(response, limit=3)
        response.close()
        connection.close()
        self.assertTrue(self.wait_for(lambda: FakeLlamaCpp.aborted), "generation must stop when nobody is reading")
        self.assertTrue(self.wait_for(lambda: len(self.saved()) == 2))
        self.assertLess(len(self.saved()[-1]["content"].split()), 200)

    def test_problems_before_any_text_are_ordinary_json_errors(self):
        FakeLlamaCpp.n_ctx = 2048
        status, error = self.stream("Summarize this.", words(1900, "tok"))
        self.assertEqual(status, 400)
        self.assertIn("too long for the running model's working memory", error["error"])
        FakeLlamaCpp.reset(loading=True)
        status, error = self.stream()
        self.assertEqual(status, 503)
        self.assertIn("still loading", error["error"])
        FakeLlamaCpp.reset()
        connection, response, _id = self.open_stream(request_id="short")
        self.assertEqual(response.status, 400)
        self.assertIn("request id", json.loads(response.read())["error"])
        connection.close()
        self.assertEqual(self.saved(), [])

    def test_an_empty_streamed_reply_is_an_error_and_is_not_saved(self):
        FakeLlamaCpp.reply_text = ""
        FakeLlamaCpp.finish_reason = "length"
        status, error = self.stream()
        self.assertEqual(status, 503)
        self.assertIn("output limit", error["error"])
        self.assertEqual(self.saved(), [])

    def test_a_model_that_dies_mid_reply_is_reported_and_nothing_is_saved(self):
        FakeLlamaCpp.reply_text = words(50)
        FakeLlamaCpp.die_after = 4
        status, events = self.stream()
        self.assertEqual(status, 200)
        self.assertEqual([event["type"] for event in events], ["delta"] * 4 + ["error"])
        self.assertIn("stopped partway", events[-1]["error"])
        self.assertEqual(self.saved(), [])

    def test_a_cut_off_streamed_reply_is_flagged(self):
        FakeLlamaCpp.finish_reason = "length"
        _status, events = self.stream()
        self.assertTrue(events[-1]["truncated"])
        self.assertEqual(len(self.saved()), 2)

    def test_overflow_while_streaming_is_retried_without_history(self):
        excerpt = words(1500, "tok")
        self.stream("First?", excerpt)
        FakeLlamaCpp.n_ctx = 3000
        FakeLlamaCpp.tokenize_ratio = 0.5
        self.model._token_cache.clear()
        status, events = self.stream("Second?", excerpt)
        self.assertEqual((status, FakeLlamaCpp.rejected), (200, 1))
        self.assertEqual((events[-1]["type"], events[-1]["history_dropped"]), ("done", 2))
        self.assertEqual(len(self.saved()), 4)

    def test_a_redirect_is_refused_when_streaming(self):
        target = ThreadingHTTPServer(("127.0.0.1", 0), RedirectTarget)
        threading.Thread(target=target.serve_forever, daemon=True).start()
        self.addCleanup(target.server_close)
        self.addCleanup(target.shutdown)
        RedirectTarget.hits = 0
        FakeLlamaCpp.redirect_chat = f"http://127.0.0.1:{target.server_port}/v1/chat/completions"
        status, error = self.stream()
        self.assertEqual(status, 503)
        self.assertIn("redirect", error["error"])
        self.assertEqual(RedirectTarget.hits, 0)
        self.assertEqual(self.saved(), [])

    def test_stream_and_stop_need_the_local_token(self):
        connection, response, _id = self.open_stream(token="wrong")
        self.assertEqual(response.status, 403)
        response.read()
        connection.close()
        self.assertEqual(self.call("POST", "/api/chat/stop", {"request_id": "request-0001"}, token="wrong")[0], 403)
        self.assertEqual(FakeLlamaCpp.chats, [])

    def test_a_refusal_is_heard_however_long_the_message_was(self):
        """Closing on an unread body made Windows drop the connection, and the reason with it."""
        long = "x" * 3_000_000
        for _ in range(5):
            status, error = self.call("POST", "/api/chat", {"project_code": "GENERAL", "prompt": long})
            self.assertEqual((status, error["error"]), (400, "That is too much text for one request."))
            status, error = self.call("POST", "/api/chat", {"project_code": "GENERAL", "prompt": long}, token="wrong")
            self.assertEqual((status, error["error"]), (403, "Untrusted request."))
        self.assertEqual(FakeLlamaCpp.chats, [])

    def test_switching_needs_the_one_click_launcher(self):
        status, info = self.call("GET", "/api/models")
        self.assertEqual((info["can_switch"], info["switch"]), (False, None))
        status, error = self.call("POST", "/api/models/switch", {"file": "Fake-Q4_K_M.gguf"})
        self.assertEqual(status, 400)
        self.assertIn("Start Jason Local AI", error["error"])


class SwitchRuleTests(StreamingHarness, unittest.TestCase):
    """The same app with a model runner attached."""

    def make_runner(self):
        return StubRunner()

    def test_a_model_is_not_switched_while_a_reply_is_being_written(self):
        FakeLlamaCpp.reply_text = words(200)
        FakeLlamaCpp.chunk_delay = 0.02
        connection, response, request_id = self.open_stream()
        self.events(response, limit=2)
        status, error = self.call("POST", "/api/models/switch", {"file": "Other.gguf"})
        self.assertEqual(status, 400)
        self.assertIn("Wait for the current reply", error["error"])
        self.assertEqual(self.runner.requests, [])
        self.call("POST", "/api/chat/stop", {"request_id": request_id})
        self.events(response)
        connection.close()
        self.assertEqual(self.call("POST", "/api/models/switch", {"file": "Other.gguf"})[0], 200)
        self.assertEqual(self.runner.requests, ["Other.gguf"])

    def test_messages_are_refused_while_the_model_is_being_switched(self):
        self.runner.switching = True
        status, error = self.stream()
        self.assertEqual(status, 503)
        self.assertIn("being switched", error["error"])
        status, error = self.call("POST", "/api/chat", {"project_code": "GENERAL", "prompt": "Hello"})
        self.assertEqual(status, 503)
        self.assertEqual(FakeLlamaCpp.chats, [])
        self.assertEqual(self.saved(), [])
        self.assertEqual(self.call("GET", "/api/models")[1]["switch"]["state"], "switching")

    def test_streaming_still_works_and_switching_is_offered(self):
        self.assertTrue(self.call("GET", "/api/models")[1]["can_switch"])
        status, events = self.stream()
        self.assertEqual((status, events[-1]["type"]), (200, "done"))


if __name__ == "__main__":
    unittest.main()
