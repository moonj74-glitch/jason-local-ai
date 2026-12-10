"""Working-memory (context) budgeting against a fake llama.cpp that counts tokens and rejects overflow.

The fake counts one token per word, reports its context size on /props, counts on
/tokenize and refuses a chat whose prompt exceeds the context with llama.cpp's own
error shape. No GPU, no real model, synthetic text only.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from local_ai.model import (MAX_REPLY_TOKENS, MIN_REPLY_TOKENS, ContextTooLarge, LocalModel, ModelRejected,
                            ModelUnavailable, fit_context)
from local_ai.models import SETTINGS_FILE, ModelCatalog
from local_ai.server import make_server
from local_ai.storage import Store


def words(count: int, word: str = "word") -> str:
    return " ".join([word] * count)


class FakeLlamaCpp(BaseHTTPRequestHandler):
    n_ctx = 4096
    tokenize_ratio = 1.0      # below 1 simulates a tokenizer count that is too low
    has_props = True
    loading = False
    finish_reason = "stop"
    model_id = "Fake-Q4_K_M.gguf"
    reply_text = "A synthetic reply."
    chunk_delay = 0.0         # seconds between streamed pieces
    first_delay = 0.0         # seconds before the first streamed piece
    die_after = None          # close the stream after this many pieces, without finishing
    redirect_chat = ""        # answer a chat with a redirect to this address
    aborted = False           # the client closed the stream before it finished
    chats = []
    tokenize_calls = 0
    rejected = 0
    key = ""                  # like llama.cpp's --api-key: every route but /health then needs "Bearer <key>"

    @classmethod
    def reset(cls, **settings):
        cls.n_ctx, cls.tokenize_ratio, cls.has_props, cls.loading, cls.finish_reason = 4096, 1.0, True, False, "stop"
        cls.model_id, cls.reply_text = "Fake-Q4_K_M.gguf", "A synthetic reply."
        cls.chunk_delay, cls.first_delay, cls.die_after, cls.redirect_chat, cls.aborted = 0.0, 0.0, None, "", False
        cls.chats, cls.tokenize_calls, cls.rejected, cls.key = [], 0, 0, ""
        for name, value in settings.items():
            setattr(cls, name, value)

    def log_message(self, *_args):
        pass

    def send(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def locked(self) -> bool:
        key = FakeLlamaCpp.key
        if key and self.path != "/health" and self.headers.get("Authorization") != f"Bearer {key}":
            self.send(401, {"error": {"code": 401, "message": "Invalid API Key", "type": "authentication_error"}})
            return True
        return False

    def do_GET(self):
        cls = FakeLlamaCpp
        if self.locked():
            return
        if self.path == "/props" and cls.has_props:
            self.send(200, {"default_generation_settings": {"n_ctx": cls.n_ctx}, "total_slots": 1})
        elif self.path == "/props":
            self.send(404, {"error": {"code": 404, "message": "File Not Found", "type": "not_found_error"}})
        elif self.path == "/health":
            self.send(200, {"status": "ok"})
        else:
            self.send(200, {"data": [{"id": cls.model_id}]})

    def do_POST(self):
        cls = FakeLlamaCpp
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.locked():
            return
        if self.path == "/tokenize":
            cls.tokenize_calls += 1
            self.send(200, {"tokens": [0] * int(len(body["content"].split()) * cls.tokenize_ratio)})
            return
        if cls.loading:
            self.send(503, {"error": {"code": 503, "message": "Loading model", "type": "unavailable_error"}})
            return
        prompt_tokens = sum(len(m["content"].split()) + 8 for m in body["messages"])
        if prompt_tokens > cls.n_ctx:
            cls.rejected += 1
            self.send(400, {"error": {"code": 400, "type": "exceed_context_size_error",
                                      "message": "the request exceeds the available context size, try increasing it",
                                      "n_prompt_tokens": prompt_tokens, "n_ctx": cls.n_ctx}})
            return
        if cls.redirect_chat:
            self.send_response(302)
            self.send_header("Location", cls.redirect_chat)
            self.end_headers()
            return
        cls.chats.append(body)
        if body.get("stream"):
            self.stream_reply()
            return
        self.send(200, {"choices": [{"message": {"content": cls.reply_text}, "finish_reason": cls.finish_reason}],
                        "timings": {"predicted_per_second": 51.26}})

    def stream_reply(self):
        """llama.cpp's server-sent events: one piece per event, then a finish event and [DONE]."""
        cls = FakeLlamaCpp
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(data):
            self.wfile.write(b"data: " + (data if isinstance(data, bytes) else json.dumps(data).encode()) + b"\n\n")
            self.wfile.flush()

        try:
            event({"choices": [{"index": 0, "finish_reason": None, "delta": {"role": "assistant", "content": None}}]})
            waited = 0.0
            while waited < cls.first_delay:
                time.sleep(0.05)
                waited += 0.05
                event({"choices": []})      # keep-alive, so a closed client is noticed while "thinking"
            for number, piece in enumerate(re.findall(r"\S+\s*", cls.reply_text), 1):
                if cls.die_after is not None and number > cls.die_after:
                    return
                event({"choices": [{"index": 0, "finish_reason": None, "delta": {"content": piece}}]})
                if cls.chunk_delay:
                    time.sleep(cls.chunk_delay)
            event({"choices": [{"index": 0, "finish_reason": cls.finish_reason, "delta": {}}],
                   "timings": {"predicted_per_second": 51.26}})
            event(b"[DONE]")
        except OSError:
            cls.aborted = True


class FitContextTests(unittest.TestCase):
    @staticmethod
    def count(text):
        return len(text.split()) + 8

    def conversation(self, exchanges, size):
        history = []
        for index in range(exchanges):
            history += [{"role": "user", "content": words(size, f"q{index}")},
                        {"role": "assistant", "content": words(size, f"a{index}")}]
        return [{"role": "system", "content": words(50)}, *history, {"role": "user", "content": words(20)}]

    def test_everything_is_kept_when_it_fits(self):
        messages = self.conversation(3, 100)
        fitted, dropped, tokens = fit_context(messages, self.count, 4096)
        self.assertEqual((fitted, dropped), (messages, 0))
        self.assertLessEqual(tokens, 4096 - MAX_REPLY_TOKENS)

    def test_oldest_whole_exchanges_are_dropped_first(self):
        messages = self.conversation(10, 200)
        fitted, dropped, tokens = fit_context(messages, self.count, 4096)
        self.assertEqual(fitted[0], messages[0])
        self.assertEqual(fitted[-1], messages[-1])
        self.assertEqual(fitted[1:-1], messages[1 + dropped:-1], "the kept history must be the newest, in order")
        self.assertGreater(dropped, 0)
        self.assertEqual(dropped % 2, 0, "exchanges are never split")
        self.assertEqual(fitted[1]["role"], "user")
        self.assertLessEqual(tokens, 4096 - MAX_REPLY_TOKENS, "room for a full reply is kept")

    def test_a_large_excerpt_leaves_no_room_for_history_but_still_sends(self):
        messages = self.conversation(4, 100)
        messages[-1]["content"] = words(3500)
        fitted, dropped, tokens = fit_context(messages, self.count, 4096)
        self.assertEqual(len(fitted), 2)
        self.assertEqual(dropped, 8)
        self.assertLessEqual(tokens, 4096 - MIN_REPLY_TOKENS)

    def test_a_message_that_cannot_fit_is_refused_with_numbers(self):
        messages = self.conversation(0, 0)
        messages[-1]["content"] = words(5000)
        with self.assertRaises(ContextTooLarge) as caught:
            fit_context(messages, self.count, 4096)
        text = str(caught.exception)
        self.assertIn("4,096", text)
        self.assertIn("Shorten the excerpt", text)
        self.assertIn("Nothing was sent or saved", text)


class BudgetedChatTests(unittest.TestCase):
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
        self.app = make_server(self.store, self.model, 0, catalog)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)
        self.base = f"http://127.0.0.1:{self.app.server_port}"
        self.token = self.call("/api/bootstrap")["csrf_token"]

    def call(self, path, body=None, expected=200):
        request = urllib.request.Request(self.base + path, method="POST" if body is not None else "GET")
        if body is not None:
            request.data = json.dumps(body).encode()
            request.add_header("Content-Type", "application/json")
            request.add_header("X-LAI-Token", self.token)
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, expected)
            return json.loads(response.read())

    def chat(self, prompt, evidence="", expected=200):
        return self.call("/api/chat", {"project_code": "GENERAL", "prompt": prompt, "evidence": evidence}, expected)

    def test_a_long_document_conversation_keeps_working(self):
        """Before this fix the third message overflowed a 4,096-token context and failed."""
        excerpt = words(1900, "tok")            # 7,600 characters, inside the app's 12,000 limit
        results = [self.chat(f"Question {number}?", excerpt) for number in range(1, 6)]
        self.assertEqual(FakeLlamaCpp.rejected, 0, "the app must never send more than the model can hold")
        self.assertEqual(results[0]["history_dropped"], 0)
        self.assertGreater(results[-1]["history_dropped"], 0)
        self.assertEqual(results[-1]["context_tokens"], 4096)
        self.assertEqual(results[-1]["tokens_per_second"], 51.3)
        self.assertEqual(len(self.call("/api/project/GENERAL")["messages"]), 10, "every exchange stays saved")
        for request in FakeLlamaCpp.chats:
            sent = sum(len(m["content"].split()) + 8 for m in request["messages"])
            self.assertLessEqual(sent + MIN_REPLY_TOKENS, 4096)
            self.assertLessEqual(request["max_tokens"], MAX_REPLY_TOKENS)
            self.assertGreaterEqual(request["max_tokens"], MIN_REPLY_TOKENS)

    def test_short_chats_get_room_for_a_full_length_reply(self):
        self.chat("Hello")
        self.assertEqual(FakeLlamaCpp.chats[-1]["max_tokens"], MAX_REPLY_TOKENS)

    def test_a_bigger_context_keeps_more_history(self):
        excerpt = words(1900, "tok")
        for number in range(3):
            self.chat(f"Question {number}?", excerpt)
        FakeLlamaCpp.n_ctx = 16384
        self.assertEqual(self.chat("Question 3?", excerpt)["history_dropped"], 0)
        self.assertEqual(self.call("/api/models")["running"]["context_tokens"], 16384)

    def test_a_message_too_long_for_the_model_is_refused_clearly_and_not_saved(self):
        FakeLlamaCpp.n_ctx = 2048
        error = self.chat("Summarize this.", words(1900, "tok"), expected=400)
        self.assertIn("too long for the running model's working memory", error["error"])
        self.assertIn("2,048", error["error"])
        self.assertEqual(FakeLlamaCpp.chats, [], "nothing may be sent to the model")
        self.assertEqual(self.call("/api/project/GENERAL")["messages"], [])

    def test_a_low_token_count_is_recovered_by_dropping_history(self):
        excerpt = words(1500, "tok")
        self.chat("First?", excerpt)
        FakeLlamaCpp.n_ctx = 3000
        FakeLlamaCpp.tokenize_ratio = 0.5       # the count now reports half the real size
        self.model._token_cache.clear()
        result = self.chat("Second?", excerpt)
        self.assertEqual(FakeLlamaCpp.rejected, 1, "the first attempt overflows; the retry must succeed")
        self.assertEqual(result["history_dropped"], 2)
        self.assertEqual(len(FakeLlamaCpp.chats[-1]["messages"]), 2)
        self.assertEqual(len(self.call("/api/project/GENERAL")["messages"]), 4)

    def test_overflow_with_no_history_left_is_reported_as_too_long(self):
        FakeLlamaCpp.n_ctx = 2500
        FakeLlamaCpp.tokenize_ratio = 0.25      # the count says it fits; the model says it does not
        error = self.chat("Summarize this.", words(2900, "tok"), expected=400)
        self.assertEqual(FakeLlamaCpp.rejected, 1)
        self.assertIn("too long for the running model's working memory", error["error"])
        self.assertNotIn("unavailable", error["error"])
        self.assertEqual(self.call("/api/project/GENERAL")["messages"], [])

    def test_a_cut_off_reply_is_flagged_and_still_saved(self):
        FakeLlamaCpp.finish_reason = "length"
        self.assertTrue(self.chat("Write a long answer.")["truncated"])
        FakeLlamaCpp.finish_reason = "stop"
        self.assertFalse(self.chat("Write a short answer.")["truncated"])
        self.assertEqual(len(self.call("/api/project/GENERAL")["messages"]), 4)

    def test_the_model_servers_own_refusal_is_passed_on(self):
        FakeLlamaCpp.loading = True
        error = self.chat("Hello", expected=503)
        self.assertIn("still loading", error["error"])
        self.assertNotIn("unavailable", error["error"])
        with self.assertRaises(ModelRejected) as caught:
            self.model._json_request("/v1/chat/completions", {"messages": []})
        self.assertEqual(caught.exception.kind, "loading")
        self.assertIsInstance(caught.exception, ModelUnavailable)

    def test_token_counts_are_cached_and_only_asked_of_llama_cpp(self):
        self.chat("One")
        self.chat("Two")
        after_two = FakeLlamaCpp.tokenize_calls
        self.chat("Three")
        self.assertLessEqual(FakeLlamaCpp.tokenize_calls - after_two, 3, "old messages are not counted again")
        FakeLlamaCpp.reset(has_props=False)
        other = LocalModel(f"http://127.0.0.1:{self.llama.server_port}", timeout=5)
        reply = other.reply([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
        self.assertEqual(FakeLlamaCpp.tokenize_calls, 0, "a server that does not report /props is not asked to count")
        self.assertFalse(reply.context_known)
        self.assertEqual(reply.context_tokens, 4096)

    def test_working_memory_choice_is_validated_and_saved(self):
        info = self.call("/api/models")
        self.assertEqual((info["context_next"], info["context_options"]), (4096, [4096, 8192, 16384]))
        self.assertEqual(self.call("/api/models/context", {"ctx_size": 8192})["context_next"], 8192)
        for bad in (5000, "8192", True, None):
            self.call("/api/models/context", {"ctx_size": bad}, expected=400)
        self.assertEqual(self.call("/api/models")["context_next"], 8192)


if __name__ == "__main__":
    unittest.main()
