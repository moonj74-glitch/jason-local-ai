"""The browser checks may ignore one harmless console error. This proves they ignore nothing else. Needs no browser."""

import unittest

from browser_check import console_problems

APP = "http://127.0.0.1:50001"


def failed(status, path, origin=APP):
    return (f"Failed to load resource: the server responded with a status of {status} (Whatever)", origin + path)


class ConsoleProblems(unittest.TestCase):
    def test_only_the_missing_tab_icon_of_this_app_is_ignored(self):
        self.assertEqual(console_problems([failed(404, "/favicon.ico")], [APP], []), [])
        for other in (failed(404, "/app.js"), failed(404, "/api/favicon.ico"), failed(404, "/favicon.ico?x=1"), failed(500, "/favicon.ico"),
                      failed(404, "/favicon.ico", "http://127.0.0.1:50002"), failed(404, "/favicon.ico", "https://example.invalid"),
                      ("uncaught: ReferenceError: favicon.ico 404", ""), ("Refused to load the image '/favicon.ico' 404", APP + "/favicon.ico")):
            with self.subTest(other):
                self.assertEqual(len(console_problems([failed(404, "/favicon.ico"), other], [APP], [])), 1)

    def test_a_failure_made_on_purpose_must_happen_once_and_only_there(self):
        wanted = [(503, "/api/chat/stream")]
        self.assertEqual(console_problems([failed(503, "/api/chat/stream")], [APP], wanted), [])
        self.assertEqual(len(console_problems([], [APP], wanted)), 1)
        self.assertEqual(len(console_problems([failed(503, "/api/chat/stream")] * 2, [APP], wanted)), 1)
        self.assertEqual(len(console_problems([failed(503, "/api/models")], [APP], wanted)), 2)


if __name__ == "__main__":
    unittest.main()
