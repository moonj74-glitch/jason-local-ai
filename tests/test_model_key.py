"""The model client and its per-launch key, against a fake llama.cpp that enforces --api-key."""

from http.server import ThreadingHTTPServer
import threading
import unittest

from local_ai.model import LocalModel, ModelRejected
from test_context_budget import FakeLlamaCpp

KEY = "synthetic-test-key-0123456789abcdefghijklmnop"
MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "Reply with exactly LAI-KEY-CHECK"}]


class ModelKeyTests(unittest.TestCase):
    def setUp(self):
        FakeLlamaCpp.reset(key=KEY)
        self.addCleanup(FakeLlamaCpp.reset)
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlamaCpp)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def test_the_right_key_works(self):
        model = LocalModel(self.url, api_key=KEY)
        self.assertTrue(model.describe()["ok"])
        self.assertTrue(model.reply(MESSAGES).text)
        self.assertEqual(len(FakeLlamaCpp.chats), 1)

    def test_no_key_or_a_wrong_key_is_refused_before_anything_is_generated(self):
        for key in ("", "wrong-key"):
            model = LocalModel(self.url, api_key=key)
            with self.assertRaises(ModelRejected) as refused:
                model.reply(MESSAGES)
            self.assertIn("No cloud fallback", str(refused.exception))
            self.assertNotIn(KEY, str(refused.exception))
        self.assertEqual(FakeLlamaCpp.chats, [], "a refused request must not reach generation")

    def test_the_probe_tells_a_protected_server_from_an_open_one(self):
        self.assertTrue(LocalModel(self.url, timeout=1).refuses_without_key())
        FakeLlamaCpp.key = ""
        self.assertFalse(LocalModel(self.url, timeout=1).refuses_without_key())


class CompareStartTests(unittest.TestCase):
    def test_compare_will_not_use_a_model_it_did_not_start(self):
        from unittest import mock
        from local_ai import compare, launcher
        with mock.patch.object(launcher, "port_in_use", return_value=True), \
                mock.patch.object(launcher.subprocess, "Popen") as popen, mock.patch("builtins.print"):
            with self.assertRaises(SystemExit) as stopped:
                compare.main()
        self.assertEqual(stopped.exception.code, 1)
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
