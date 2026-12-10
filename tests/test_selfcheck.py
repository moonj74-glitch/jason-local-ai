"""The double-click self-check, with a fake llama.cpp, fake process and fake GPU reading."""

from http.server import ThreadingHTTPServer
import hashlib
import os
from pathlib import Path
import platform
import re
import tempfile
import threading
import unittest
from unittest import mock

from local_ai import launcher, selfcheck
from local_ai.models import SETTINGS_FILE, ModelCatalog
from test_context_budget import FakeLlamaCpp
from test_launcher_integration import FakeLlama, FakeProcess
from test_model_picker import OTHER, QWEN, write_gguf


class SelfCheckTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.runtime = self.root / "LOCAL AI"
        exe = self.runtime / "llama-b9999-bin-win-cuda-12.4-x64" / "llama-server.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"fake")
        write_gguf(self.runtime / QWEN, "qwen35", "Qwen3.5 4B")
        write_gguf(self.runtime / "mmproj-F16.gguf", "clip", "vision")
        self.data = self.root / "data"
        self.settings = self.data / SETTINGS_FILE
        ModelCatalog(self.settings, self.runtime).update(next_model=QWEN, last_working=QWEN)
        self.settings_digest = hashlib.sha256(self.settings.read_bytes()).hexdigest()
        FakeLlamaCpp.reset(model_id=QWEN, reply_text="A synthetic reply of " + "many " * 60 + "words.", chunk_delay=0.005)
        FakeProcess.live = FakeProcess.max_live = 0
        llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlamaCpp)
        threading.Thread(target=llama.serve_forever, daemon=True).start()
        self.addCleanup(llama.server_close)
        self.addCleanup(llama.shutdown)
        self.behaviour = "ready"
        self.processes = []
        self.tests_result = (0, "." * 77 + "\n" + "-" * 70 + "\nRan 77 tests in 12.345s\n\nOK\n")
        self.port_busy = False
        platform.uname()  # Windows runs `ver` through Popen on first call; cache it before Popen is faked.
        patches = [
            mock.patch.dict(os.environ, {"LAI_DATA_DIR": str(self.data), "LAI_RUNTIME_DIR": str(self.runtime),
                                         "LAI_CHECK_NO_OPEN": "1"}),
            mock.patch.object(selfcheck, "run_unit_tests", side_effect=lambda: self.tests_result),
            mock.patch.object(selfcheck, "gpu_query", return_value={"name": "Fake RTX 4070 Laptop GPU", "driver": "999.99",
                                                                    "total_mib": 8188, "used_mib": 3120}),
            mock.patch.object(selfcheck, "port_in_use", side_effect=lambda _port: self.port_busy),
            mock.patch.object(selfcheck.subprocess, "Popen", side_effect=self.popen),
            mock.patch.object(selfcheck, "REPORT_DIR", self.root / "reports"),
            mock.patch.object(selfcheck, "home_text", return_value=str(self.root)),
            mock.patch.object(launcher, "MODEL_PORT", llama.server_port),
            mock.patch.object(launcher, "READY_SECONDS", 1),
            mock.patch("sys.stdout"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("LAI_SERVER_EXE", "LAI_MODEL_FILE"):
            os.environ.pop(name, None)

    def popen(self, command, cwd=None, stdout=None, stderr=None, env=None):
        stdout.write(b"build: 9999 (fake) with CUDA\nload_tensors: offloaded 33/33 layers to GPU\nsynthetic last log line\n")
        process = FakeProcess(command, self.behaviour, cwd, env)
        FakeLlamaCpp.key = FakeLlama.key     # the self-check's fake model server is FakeLlamaCpp
        self.processes.append(process)
        return process

    def check(self) -> tuple[int, str]:
        code = selfcheck.main()
        reports = list((self.root / "reports").glob("*.txt"))
        self.assertEqual(len(reports), 1)
        self.assertRegex(reports[0].name, r"^LAI CHECK \d{4}-\d{2}-\d{2} \d{4} - Windows Self-Check\.txt$")
        return code, reports[0].read_text(encoding="utf-8")

    def status(self, text: str, name: str) -> str:
        match = re.search(rf"^  (PASS|FAIL|SKIPPED|INFO)\s+{re.escape(name)}", text, re.MULTILINE)
        self.assertIsNotNone(match, f"no result line for {name!r} in:\n{text}")
        return match.group(1)

    def assert_real_data_untouched(self):
        self.assertEqual(sorted(p.name for p in self.data.iterdir()), [SETTINGS_FILE], "no database may be created")
        self.assertEqual(hashlib.sha256(self.settings.read_bytes()).hexdigest(), self.settings_digest)

    def test_full_check_passes_writes_a_redacted_report_and_stops_the_model(self):
        code, text = self.check()
        self.assertEqual(code, 0, text)
        for name in ("Automated tests on this computer", "llama-server.exe found", "Model files found",
                     "NVIDIA GPU visible", "Start the model", "Model reports its file name (--alias)",
                     "Model reports its working memory", "Model counts tokens (/tokenize)", "Short direct answer",
                     "Speed on a longer answer", "Message through the app",
                     "Reply appears while it is written (streaming)", "Stop button ends a reply",
                     "Long document conversation fits the working memory", "Stop the model cleanly"):
            self.assertEqual(self.status(text, name), "PASS", name)
        self.assertIn("16 passed, 0 failed, 0 skipped", text)
        self.assertEqual(self.status(text, "Model refuses requests without the app's key"), "PASS")
        key = self.processes[0].env["LLAMA_API_KEY"]
        self.assertGreaterEqual(len(key), 40)
        self.assertNotIn(key, text, "the key must never reach the report")
        self.assertNotIn(key, " ".join(self.processes[0].command), "the key must not be on the command line")
        self.assertIn("77 tests in 12.345 s", text)
        self.assertIn("--device CUDA0 --gpu-layers 99 --reasoning off", text)
        self.assertIn("earlier messages left out: [0, 0, 8]", text)
        self.assertIn("offloaded 33/33 layers", text)
        self.assertIn("mmproj-F16.gguf", text)
        self.assertIn("3,120 MiB used of 8,188 MiB", text)
        self.assertNotIn(str(self.root), text, "the home folder must be written as ~")
        self.assertIn("~", text)
        self.assertEqual(len(self.processes), 1)
        self.assertTrue(self.processes[0].terminated)
        self.assertEqual(FakeProcess.live, 0)
        self.assert_real_data_untouched()

    def test_a_model_that_will_not_start_is_reported_with_its_log(self):
        self.behaviour = "exit"
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(self.status(text, "Start the model"), "FAIL")
        self.assertIn("llama.cpp exited with code 1", text)
        self.assertIn("synthetic last log line", text)
        self.assertNotIn("Short direct answer", text)
        self.assertEqual(FakeProcess.live, 0)
        self.assert_real_data_untouched()

    def test_an_already_running_model_is_left_alone(self):
        # It answers only the app that started it (its own key), so the check neither starts nor messages it.
        self.port_busy = True
        code, text = self.check()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.status(text, "Start the model"), "SKIPPED")
        self.assertNotIn("Model reports its name", text)
        self.assertNotIn("Message through the app", text)
        self.assertNotIn("Stop the model cleanly", text)
        self.assertEqual(self.processes, [])

    def test_failing_tests_are_listed(self):
        self.tests_result = (1, "FAIL: test_x (test_mod.Case.test_x)\nTraceback...\nRan 5 tests in 1.000s\n\nFAILED (failures=1)\n")
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(self.status(text, "Automated tests on this computer"), "FAIL")
        self.assertIn("FAIL: test_x (test_mod.Case.test_x)", text)
        self.assertEqual(self.status(text, "Start the model"), "PASS", "the other checks still run")

    def test_wrong_name_and_divided_working_memory_are_flagged(self):
        FakeLlamaCpp.model_id = "some-other-name"
        FakeLlamaCpp.n_ctx = 1024
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(self.status(text, "Model reports its file name (--alias)"), "FAIL")
        self.assertEqual(self.status(text, "Model reports its working memory"), "FAIL")
        self.assertIn("less than the 4,096 requested", text)
        self.assertEqual(self.status(text, "Long document conversation fits the working memory"), "FAIL")
        self.assertIn("too long for the running model's working memory", text)
        self.assertEqual(FakeProcess.live, 0)

    def test_missing_runtime_is_reported_without_starting_anything(self):
        (self.runtime / QWEN).unlink()
        write_gguf(self.runtime / OTHER, "mistral3", "Other", truncate=True)
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(self.status(text, "Model files found"), "FAIL")
        self.assertEqual(self.status(text, "Start the model"), "FAIL")
        self.assertEqual(self.processes, [])


if __name__ == "__main__":
    unittest.main()
