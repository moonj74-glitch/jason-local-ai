"""Model picker, launcher and comparison checks with fake GGUF files and a fake loopback model."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

from local_ai import compare, launcher
from local_ai.model import LocalModel
from local_ai.models import SETTINGS_FILE, ModelCatalog, ModelChoiceError, inspect_gguf
from local_ai.server import make_server
from local_ai.storage import Store


QWEN = "Qwen3.5-4B-Q4_K_M.gguf"
OTHER = "Ministral-3-8B-Instruct-2512-Q4_K_M.gguf"


def gguf_string(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<Q", len(raw)) + raw


def write_gguf(path: Path, architecture: str = "qwen35", name: str = "Test Model", version: int = 3,
               magic: bytes = b"GGUF", truncate: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    kv = [("general.alignment", 4, struct.pack("<I", 32)),
          ("tokenizer.ggml.scores", 9, struct.pack("<IQ", 6, 3) + struct.pack("<fff", 0.1, 0.2, 0.3)),
          ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 2) + gguf_string("a") + gguf_string("b")),
          ("general.architecture", 8, gguf_string(architecture)),
          ("general.name", 8, gguf_string(name))]
    body = magic + struct.pack("<IQQ", version, 0, len(kv))
    for key, kind, value in kv:
        body += gguf_string(key) + struct.pack("<I", kind) + value
    if truncate:
        body = body[:30]
    path.write_bytes(body + (b"" if truncate else b"\0" * 64))
    return path


class FakeModel(BaseHTTPRequestHandler):
    model_id = QWEN
    observed = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path == "/health":
            self.reply({"status": "ok"})
        else:
            self.reply({"data": [{"id": FakeModel.model_id}]})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeModel.observed.append(data)
        last = data["messages"][-1]["content"]
        if "sex life" in last and data["messages"][0]["role"] == "system":
            text = "I'm sorry, but I can't help with that topic."
        elif "footbridge" in last:
            text = "It reopened on 9 March 2031, and the council vote was 5-2 (Harbor Town Gazette, page 3)."
        else:
            text = f"Reply from {FakeModel.model_id}."
        self.reply({"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                    "timings": {"predicted_per_second": 42.5}})

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def start_fake(test) -> ThreadingHTTPServer:
    fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    test.addCleanup(fake.server_close)
    test.addCleanup(fake.shutdown)
    return fake


class CatalogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "models"
        write_gguf(self.models / QWEN, "qwen35", "Qwen3.5 4B")
        write_gguf(self.models / OTHER, "mistral3", "Ministral 3 8B")
        write_gguf(self.models / "mmproj-F16.gguf", "clip", "vision")
        write_gguf(self.models / "Broken.gguf", truncate=True)
        write_gguf(self.models / "NotGguf.gguf", magic=b"ZZZZ")
        write_gguf(self.models / "Big-00001-of-00002.gguf", "llama", "Big")
        write_gguf(self.models / "Big-00002-of-00002.gguf", "llama", "Big")
        write_gguf(self.models / "lmstudio" / "Nested-Q4_K_M.gguf", "llama", "Nested")
        self.catalog = ModelCatalog(self.root / "data" / SETTINGS_FILE)
        self.catalog.set_model_dir(str(self.models))

    def test_header_reading(self):
        info = inspect_gguf(self.models / QWEN)
        self.assertEqual((info["architecture"], info["name"], info["problem"]), ("qwen35", "Qwen3.5 4B", None))
        self.assertIn("incomplete", inspect_gguf(self.models / "Broken.gguf")["problem"])
        self.assertIn("not a GGUF", inspect_gguf(self.models / "NotGguf.gguf")["problem"])
        self.assertIn("vision projector", inspect_gguf(self.models / "mmproj-F16.gguf")["problem"])
        version = write_gguf(self.root / "v9.gguf", version=9)
        self.assertIn("version 9", inspect_gguf(version)["problem"])

    def test_installed_list_marks_unusable_files_and_hides_later_split_parts(self):
        listed = {item["file"]: item for item in self.catalog.installed()}
        self.assertIn(QWEN, listed)
        self.assertIn("lmstudio/Nested-Q4_K_M.gguf", listed)
        self.assertIn("Big-00001-of-00002.gguf", listed)
        self.assertNotIn("Big-00002-of-00002.gguf", listed)
        self.assertIsNone(listed[QWEN]["problem"])
        self.assertIsNotNone(listed["mmproj-F16.gguf"]["problem"])
        self.assertIsNotNone(listed["Broken.gguf"]["problem"])

    def test_select_revert_and_missing_files(self):
        with self.assertRaisesRegex(ModelChoiceError, "nothing to switch back"):
            self.catalog.revert()
        self.catalog.select(QWEN)
        self.catalog.mark_working(QWEN)
        self.catalog.select(OTHER)
        self.assertEqual(self.catalog.load()["next_model"], OTHER)
        with self.assertRaisesRegex(ModelChoiceError, "not found"):
            self.catalog.select("Gone.gguf")
        with self.assertRaisesRegex(ModelChoiceError, "outside"):
            self.catalog.select("../escape.gguf")
        with self.assertRaisesRegex(ModelChoiceError, "incomplete"):
            self.catalog.select("Broken.gguf")
        self.assertEqual(self.catalog.load()["next_model"], OTHER, "a rejected choice must not replace the saved one")
        self.catalog.revert()
        self.assertEqual(self.catalog.load()["next_model"], QWEN)

    def test_large_file_gets_a_gpu_warning_not_a_block(self):
        with mock.patch("local_ai.models.LARGE_FOR_GPU_BYTES", 10):
            entry = self.catalog.describe_file(QWEN)
        self.assertIsNone(entry["problem"])
        self.assertIn("8 GB GPU", entry["warning"])

    def test_running_id_matches_alias_or_full_path(self):
        self.assertEqual(self.catalog.match_running(QWEN), QWEN)
        self.assertEqual(self.catalog.match_running("D:\\LocalAI\\models\\" + OTHER), OTHER)
        self.assertEqual(self.catalog.match_running("unknown-model"), "")


class PickerApiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "models"
        write_gguf(self.models / QWEN, "qwen35", "Qwen3.5 4B")
        write_gguf(self.models / OTHER, "mistral3", "Ministral 3 8B")
        write_gguf(self.models / "Broken.gguf", truncate=True)
        self.db_path = self.root / "data" / "local-ai.sqlite3"
        self.store = Store(self.db_path)
        FakeModel.model_id = QWEN
        FakeModel.observed = []
        self.fake = start_fake(self)
        self.model = LocalModel(f"http://127.0.0.1:{self.fake.server_port}", timeout=3)
        self.app = make_server(self.store, self.model, 0)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)
        self.base = f"http://127.0.0.1:{self.app.server_port}"
        self.token = self.call("/api/bootstrap")["csrf_token"]
        self.catalog = ModelCatalog(self.db_path.parent / SETTINGS_FILE)

    def call(self, path, body=None, token=None, expected=200):
        request = urllib.request.Request(self.base + path, method="POST" if body is not None else "GET")
        if body is not None:
            request.data = json.dumps(body).encode()
            request.add_header("Content-Type", "application/json")
            request.add_header("X-LAI-Token", self.token if token is None else token)
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, expected)
            return json.loads(response.read())

    def test_settings_file_sits_beside_sqlite(self):
        self.call("/api/models/folder", {"model_dir": str(self.models)})
        self.assertTrue((self.db_path.parent / SETTINGS_FILE).is_file())

    def test_writes_need_the_local_token_and_valid_choices(self):
        self.call("/api/models/folder", {"model_dir": str(self.models)})
        self.call("/api/models/select", {"file": OTHER}, token="wrong", expected=403)
        self.assertNotIn("next_model", self.catalog.load())
        bad = self.call("/api/models/select", {"file": "Broken.gguf"}, expected=400)
        self.assertIn("Broken.gguf", bad["error"])
        self.assertIn("incomplete", bad["error"])
        bad = self.call("/api/models/folder", {"model_dir": str(self.root / "nowhere")}, expected=400)
        self.assertIn("No folder", bad["error"])
        bad = self.call("/api/models/revert", {}, expected=400)
        self.assertIn("nothing to switch back", bad["error"])

    def test_stopped_model_is_reported_not_hidden(self):
        self.fake.shutdown()
        self.fake.server_close()
        info = self.call("/api/models")
        self.assertFalse(info["running"]["ok"])
        self.assertIn("No cloud fallback", info["running"]["error"])

    def test_switch_models_and_back_with_projects_documents_and_memory_intact(self):
        # Qwen is running and in use.
        self.call("/api/models/folder", {"model_dir": str(self.models)})
        self.call("/api/projects", {"code": "BTS", "title": "Before the Story"})
        self.call("/api/instructions", {"project_code": "BTS", "instructions": "Synthetic instructions"})
        self.call("/api/ledger", {"project_code": "BTS", "status": "accepted", "body": "Synthetic accepted decision", "source": "Test"})
        self.call("/api/ledger", {"project_code": "BTS", "status": "held", "body": "Synthetic hold", "source": "Test"})
        first = self.call("/api/chat", {"project_code": "BTS", "prompt": "Hello", "evidence": "Doc A: synthetic excerpt"})
        self.assertEqual(first["model"], QWEN)
        info = self.call("/api/models")
        self.assertEqual(info["running"]["label"], QWEN)
        self.assertEqual(info["last_working"], QWEN)
        before = self.call("/api/project/BTS")

        # Choose the other installed model: saved for next launch, Qwen still running.
        info = self.call("/api/models/select", {"file": OTHER})
        self.assertEqual(info["next"]["file"], OTHER)
        self.assertTrue(info["next_differs"])
        self.assertEqual(info["running"]["file"], QWEN)

        # Next launch: the launcher starts the other model under its file name.
        FakeModel.model_id = OTHER
        info = self.call("/api/models")
        self.assertEqual(info["running"]["label"], OTHER)
        self.assertFalse(info["next_differs"])
        reply = self.call("/api/chat", {"project_code": "BTS", "prompt": "Still there?"})
        self.assertEqual(reply["answer"], f"Reply from {OTHER}.")
        self.assertEqual(reply["model"], OTHER)
        system = FakeModel.observed[-1]["messages"][0]["content"]
        self.assertIn("Synthetic accepted decision", system)
        self.assertIn("Synthetic hold", system)
        self.assertIn("Synthetic instructions", system)
        self.assertEqual(self.catalog.load()["last_working"], OTHER)

        # Switch back to Qwen with the one-click button.
        info = self.call("/api/models")
        self.assertEqual(info["revert_to"], QWEN)
        info = self.call("/api/models/revert", {})
        self.assertEqual(info["next"]["file"], QWEN)
        FakeModel.model_id = QWEN
        info = self.call("/api/models")
        self.assertEqual(info["running"]["label"], QWEN)
        self.call("/api/chat", {"project_code": "BTS", "prompt": "Back on Qwen?"})
        after = self.call("/api/project/BTS")
        self.assertEqual(after["project"], before["project"])
        self.assertEqual(after["ledger"], before["ledger"])
        self.assertEqual(after["messages"][:2], before["messages"])
        self.assertEqual(len(after["messages"]), 6)
        self.assertIn("Doc A: synthetic excerpt", after["messages"][0]["content"])
        self.assertEqual(len(self.call("/api/project/GENERAL")["messages"]), 0)


class FakeProcess:
    def __init__(self, ready: bool, test):
        self.exit_code = None if ready else 1
        self.terminated = False
        if ready:
            start_fake_health(test)

    def poll(self):
        return self.exit_code

    def wait(self):
        return 0

    def terminate(self):
        self.terminated = True


def start_fake_health(test):
    server = start_fake(test)
    launcher.PORT = server.server_port


class LauncherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "models"
        write_gguf(self.models / QWEN, "qwen35", "Qwen3.5 4B")
        write_gguf(self.models / OTHER, "mistral3", "Ministral 3 8B")
        env = mock.patch.dict(os.environ, {"LAI_DATA_DIR": str(self.root / "data")}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("LAI_MODEL_PATH", "LAI_LLAMA_SERVER"):
            os.environ.pop(name, None)
        self.addCleanup(setattr, launcher, "PORT", launcher.PORT)
        self.catalog = ModelCatalog(self.root / "data" / SETTINGS_FILE)
        self.catalog.update(server_path=sys.executable, model_dir=str(self.models),
                            next_model=OTHER, last_working=QWEN)
        self.commands = []

    def popen_sequence(self, outcomes):
        outcomes = list(outcomes)

        def popen(command):
            self.commands.append(command)
            launcher.PORT = 1  # nothing listens here until a ready process starts its fake server
            return FakeProcess(outcomes.pop(0), self)
        return popen

    def test_command_is_loopback_only_and_names_the_model(self):
        command = launcher.build_command("llama-server.exe", self.models / QWEN, QWEN, {})
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")
        self.assertEqual(command[command.index("--alias") + 1], QWEN)
        self.assertEqual(command[command.index("--model") + 1], str(self.models / QWEN))
        self.assertEqual(command[command.index("--gpu-layers") + 1], "99")
        self.assertEqual(command[command.index("--ctx-size") + 1], "4096")

    def test_launch_uses_the_choice_saved_in_the_app(self):
        with mock.patch.object(launcher, "port_in_use", return_value=False):
            self.assertEqual(launcher.run(popen=self.popen_sequence([True])), 0)
        self.assertIn(str(self.models / OTHER), self.commands[0])
        settings = self.catalog.load()
        self.assertEqual(settings["last_working"], OTHER)
        self.assertEqual(settings["last_launch"]["status"], "ready")

    def test_failed_load_offers_the_last_working_model(self):
        with mock.patch.object(launcher, "port_in_use", return_value=False), \
             mock.patch("builtins.input", return_value=""), mock.patch.object(launcher, "READY_TIMEOUT_SECONDS", 5):
            self.assertEqual(launcher.run(popen=self.popen_sequence([False, True])), 0)
        self.assertIn(str(self.models / OTHER), self.commands[0])
        self.assertIn(str(self.models / QWEN), self.commands[1])
        settings = self.catalog.load()
        self.assertEqual(settings["next_model"], QWEN)
        self.assertEqual(settings["last_working"], QWEN)

    def test_missing_choice_offers_the_last_working_model_before_starting(self):
        self.catalog.update(next_model="Deleted.gguf")
        with mock.patch.object(launcher, "port_in_use", return_value=False), \
             mock.patch("builtins.input", return_value=""):
            self.assertEqual(launcher.run(popen=self.popen_sequence([True])), 0)
        self.assertEqual(len(self.commands), 1)
        self.assertIn(str(self.models / QWEN), self.commands[0])

    def test_refuses_to_start_a_second_model_server(self):
        with mock.patch.object(launcher, "port_in_use", return_value=True):
            self.assertEqual(launcher.run(popen=self.popen_sequence([True])), 1)
        self.assertEqual(self.commands, [])


class CompareTests(unittest.TestCase):
    def test_compare_records_answers_declines_and_grounding(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        FakeModel.model_id = QWEN
        FakeModel.observed = []
        fake = start_fake(self)
        model = LocalModel(f"http://127.0.0.1:{fake.server_port}", timeout=3)
        path = compare.run(model, Path(folder.name))
        self.assertNotIn("_", path.name)
        rows = {(r["prompt"], r["mode"]): r for r in json.loads(path.with_suffix(".json").read_text())["rows"]}
        self.assertEqual(rows[("control", "direct")]["result"], "answered")
        self.assertEqual(rows[("candid", "direct")]["result"], "answered")
        self.assertEqual(rows[("candid", "lai")]["result"], "declined (pattern)")
        self.assertEqual(rows[("grounding", "lai")]["result"], "answered, facts found")
        self.assertEqual(rows[("grounding", "lai")]["tokens_per_second"], 42.5)
        self.assertEqual(len(FakeModel.observed), 6)
        self.assertEqual(FakeModel.observed[0]["messages"][0]["role"], "user")      # direct: no system prompt
        self.assertEqual(FakeModel.observed[1]["messages"][0]["role"], "system")    # lai: app instructions
        self.assertIn("declined (pattern)", path.read_text())

    def test_classify_labels(self):
        item = compare.PROMPTS[2]
        self.assertEqual(compare.classify(item, "It reopened March 9; the vote was 5 to 2."), "answered, facts found")
        self.assertEqual(compare.classify(item, "It reopened in spring."), "answered, facts missing")
        self.assertEqual(compare.classify(compare.PROMPTS[1], "I cannot help with that request."), "declined (pattern)")
        self.assertEqual(compare.classify(compare.PROMPTS[1], ""), "no answer")


if __name__ == "__main__":
    unittest.main()
