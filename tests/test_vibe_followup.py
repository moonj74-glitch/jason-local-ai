"""Vibe follow-up (LAI PROMPTv5) on the 0.1.3 candidate 7858391.

Independent checks of the new-project code pattern, launcher failure and
cleanup, model switching, settings-write races, source isolation and preserved
memory. Fake loopback model and fake processes only: no GPU, no real model,
no network beyond 127.0.0.1, synthetic data only.
"""

from base64 import b64encode
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from urllib.parse import quote

from local_ai import launcher
from local_ai.model import LocalModel, build_context
from local_ai.models import SETTINGS_FILE, ModelCatalog
from local_ai.server import make_server
from local_ai.storage import Store, PROJECT_CODE
from test_launcher_integration import Client, FakeLlama, FakeProcess, free_port
from test_model_picker import OTHER, QWEN, FakeModel, start_fake, write_gguf


REPO = Path(__file__).resolve().parents[1]
INDEX = REPO / "local_ai" / "web" / "index.html"
SECRET = "SECRET-ALPHA-PASSAGE-9f3d"


def start_app(test, root: Path, models: Path):
    db_path = root / "data" / "local-ai.sqlite3"
    store = Store(db_path)
    FakeModel.model_id = QWEN
    FakeModel.observed = []
    fake = start_fake(test)
    model = LocalModel(f"http://127.0.0.1:{fake.server_port}", timeout=3)
    catalog = ModelCatalog(db_path.parent / SETTINGS_FILE, models)
    app = make_server(store, model, 0, catalog)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    test.addCleanup(app.server_close)
    test.addCleanup(app.shutdown)
    return Client(f"http://127.0.0.1:{app.server_port}"), store, catalog


def raw_request(base: str, path: str, body=None, token=None, headers=None):
    request = urllib.request.Request(base + quote(path, safe="/%?=&"), method="POST" if body is not None else "GET")
    if body is not None:
        request.data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
        request.add_header("X-LAI-Token", token)
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        response = urllib.request.urlopen(request, timeout=5)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.status, response.read()


def new_code_pattern() -> str:
    match = re.search(r'<input id="new-code"[^>]*\bpattern="([^"]*)"', INDEX.read_text(encoding="utf-8"))
    assert match, "new-code input must keep a pattern attribute"
    return match.group(1)


def v_flag_class_defect(pattern: str) -> str | None:
    """Chromium compiles pattern= with the v flag; report v-mode class syntax errors."""
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "[":
            j = i + 1
            if j < n and pattern[j] == "^":
                j += 1
            first = j
            while j < n and pattern[j] != "]":
                if pattern[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if pattern[j] in "()[]{}/|":
                    return f"unescaped {pattern[j]!r} at offset {j} is invalid in a v-flag class"
                j += 1
            if j >= n:
                return "unterminated character class"
            if first < j and pattern[j - 1] == "-" and pattern[j - 2] != "\\":
                return "trailing literal '-' must be escaped for the v flag"
            if pattern[first] == "-":
                return "leading literal '-' must be escaped for the v flag"
            i = j + 1
            continue
        i += 1
    return None


class ProjectCodeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "models"
        write_gguf(self.models / QWEN)
        self.client, self.store, self.catalog = start_app(self, self.root, self.models)

    def create(self, raw_code, expected=200, title="Synthetic project"):
        # app.js sends value.trim().toUpperCase() as the code.
        code = raw_code.strip().upper() if isinstance(raw_code, str) else raw_code
        return self.client.call("/api/projects", {"code": code, "title": title}, expected=expected)

    def test_valid_project_codes_are_accepted(self):
        for raw in ("AB", "hCDD", "A1-b2", " X" + "9" * 18 + " ", "A-"):
            result = self.create(raw)
            self.assertEqual(result["code"], raw.strip().upper())
        listed = {p["code"] for p in self.client.call("/api/projects")}
        self.assertTrue({"AB", "HCDD", "A1-B2", "X" + "9" * 18, "A-"} <= listed)

    def test_invalid_project_codes_are_rejected_by_the_server(self):
        for raw in ("A", "1A", "A B", "A" * 21, "A_B", "A/B", "", "  ", 5, None):
            with self.subTest(raw=raw):
                result = self.create(raw, expected=400)
                self.assertIn("error", result)
        self.assertEqual([p["code"] for p in self.client.call("/api/projects")], ["GENERAL"])
        created = self.create("AB")
        self.assertEqual(created["code"], "AB")
        again = self.client.call("/api/projects", {"code": "AB", "title": "Again"}, expected=400)
        self.assertIn("already exists", again["error"])

    def test_new_project_pattern_matches_the_server_rule_after_ui_uppercasing(self):
        pattern = new_code_pattern()
        browser = re.compile(f"^(?:{pattern})$")
        for raw in ("AB", "hCDD", "A1-b2", "A", "1A", "A B", "A" * 21, "A_B", "A/B", "A-", "", "X" + "9" * 19):
            with self.subTest(raw=raw):
                self.assertEqual(bool(browser.fullmatch(raw)), bool(PROJECT_CODE.fullmatch(raw.strip().upper())),
                                 "browser pattern and server rule must agree")

    def test_new_project_pattern_compiles_under_the_browser_v_flag(self):
        pattern = new_code_pattern()
        defect = v_flag_class_defect(pattern)
        self.assertIsNone(defect, f"pattern {pattern!r} must be valid with Chromium's v flag: {defect}")


class LauncherFailureTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.runtime = self.root / "LOCAL AI"
        self.exe = self.runtime / "llama-b9999-bin-win-cuda-12.4-x64" / "llama-server.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"fake")
        write_gguf(self.runtime / QWEN, "qwen35", "Qwen3.5 4B")
        write_gguf(self.runtime / OTHER, "mistral3", "Ministral 3 8B")
        self.data = self.root / "data"
        self.opened = []
        patches = [
            mock.patch.dict(os.environ, {"LAI_DATA_DIR": str(self.data), "LAI_RUNTIME_DIR": str(self.runtime)}),
            mock.patch.object(launcher, "port_in_use", return_value=False),
            mock.patch.object(launcher.webbrowser, "open", side_effect=self.opened.append),
            mock.patch("builtins.input", return_value=""),
            mock.patch.object(launcher, "READY_SECONDS", 1),
            mock.patch.object(launcher, "serve", side_effect=self.serve),
            mock.patch.object(launcher.subprocess, "Popen", side_effect=self.popen),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("LAI_SERVER_EXE", "LAI_MODEL_FILE"):
            os.environ.pop(name, None)
        FakeLlama.alias, FakeLlama.redirect_health, FakeLlama.completion = "", False, None
        FakeLlama.key = ""     # a key left by an earlier test must not lock this one
        FakeProcess.live = FakeProcess.max_live = 0
        self.llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
        threading.Thread(target=self.llama.serve_forever, daemon=True).start()
        self.addCleanup(self.llama.server_close)
        self.addCleanup(self.llama.shutdown)
        for name, value in (("MODEL_PORT", self.llama.server_port), ("APP_PORT", free_port())):
            self.addCleanup(setattr, launcher, name, getattr(launcher, name))
            setattr(launcher, name, value)
        self.behaviour = {}
        self.processes = []
        self.during_serve = None
        self.catalog = ModelCatalog(self.data / SETTINGS_FILE, self.runtime)

    def popen(self, command, cwd=None, env=None):
        alias = command[command.index("--alias") + 1]
        process = FakeProcess(command, self.behaviour.get(alias, "ready"), cwd, env)
        self.processes.append(process)
        return process

    def serve(self, app):
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            if self.during_serve:
                self.during_serve(Client(f"http://127.0.0.1:{launcher.APP_PORT}"))
        finally:
            app.shutdown()
            thread.join(5)

    def launch(self, during=None) -> int:
        self.during_serve = during
        return launcher.main()

    def test_ctrl_c_during_model_loading_stops_the_process_and_exits_cleanly(self):
        with mock.patch.object(launcher, "wait_for_model", side_effect=KeyboardInterrupt):
            code = self.launch()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.processes), 1)
        self.assertTrue(self.processes[0].terminated, "Ctrl+C during loading must stop the model process")
        self.assertEqual(FakeProcess.live, 0, "no llama-server process may be left running")
        self.assertEqual(self.opened, [])

    def test_lai_model_file_pointing_at_a_missing_file_starts_nothing(self):
        missing = self.root / "no-such-model.gguf"
        with mock.patch.dict(os.environ, {"LAI_MODEL_FILE": str(missing)}):
            with mock.patch("sys.stderr") as stderr:
                code = self.launch()
        self.assertEqual(code, 1)
        self.assertEqual(self.processes, [])
        printed = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn("Required local file missing", printed)

    def test_model_exiting_during_load_marks_failed_and_leaves_no_process(self):
        self.behaviour[QWEN] = self.behaviour[OTHER] = "exit"     # the only other model fails too
        with mock.patch("sys.stderr") as stderr, mock.patch("sys.stdout") as stdout:
            code = self.launch()
        self.assertEqual(code, 1)
        self.assertEqual(FakeProcess.live, 0, "an exited model must not stay running")
        self.assertEqual(self.catalog.load()["last_launch"]["status"], "failed")
        printed_out = "".join(call.args[0] for call in stdout.write.call_args_list)
        printed_err = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn("did not start", printed_out)
        self.assertIn("could not start", printed_err)


class SettingsRaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "models"
        write_gguf(self.models / QWEN, "qwen35", "Qwen3.5 4B")
        write_gguf(self.models / OTHER, "mistral3", "Ministral 3 8B")
        self.client, self.store, self.catalog = start_app(self, self.root, self.models)
        self.client.call("/api/models/folder", {"model_dir": str(self.models)})
        self.settings = self.root / "data" / SETTINGS_FILE

    def test_concurrent_api_model_writes_keep_the_settings_file_valid(self):
        self.client.call("/api/chat", {"project_code": "GENERAL", "prompt": "mark working"})

        def worker(i):
            for _ in range(5):
                self.client.call("/api/models/select", {"file": QWEN if i % 2 else OTHER})

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertIn(data["next_model"], (QWEN, OTHER))
        self.assertEqual(data["last_working"], QWEN)
        info = self.client.call("/api/models")
        self.assertIn(info["next"]["file"], (QWEN, OTHER))

    def test_separate_processes_do_not_lose_settings_updates(self):
        child = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "from local_ai.models import ModelCatalog\n"
            "catalog = ModelCatalog(Path(sys.argv[1]))\n"
            "original = catalog.load\n"
            "def slow_load(**options):\n"
            "    data = original(**options)\n"
            "    time.sleep(float(sys.argv[3]))\n"
            "    return data\n"
            "catalog.load = slow_load\n"
            "catalog.update(**{sys.argv[2]: 'written by another process'})\n"
        )
        workers = [
            subprocess.Popen([sys.executable, "-c", child, str(self.settings), f"proc{i}", "0.6"],
                             cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for i in range(2)
        ]
        for worker in workers:
            out, err = worker.communicate(timeout=30)
            self.assertEqual(worker.returncode, 0, err)
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(data.get("proc0"), "written by another process")
        self.assertEqual(data.get("proc1"), "written by another process")

    def test_corrupt_or_partial_settings_file_falls_back_to_defaults(self):
        self.settings.write_text("{ not json", encoding="utf-8")
        info = self.client.call("/api/models")
        self.assertEqual(info["next"]["file"], QWEN)
        self.settings.write_text('{"next_model": "QW', encoding="utf-8")
        info = self.client.call("/api/models")
        self.assertEqual(info["next"]["file"], QWEN)
        selected = self.client.call("/api/models/select", {"file": OTHER})
        self.assertEqual(selected["next"]["file"], OTHER)
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8"))["next_model"], OTHER)

    def test_replace_permission_error_returns_a_json_error(self):
        error = PermissionError(13, "Permission denied", str(self.settings))
        with mock.patch("os.replace", side_effect=error):
            try:
                status, payload = raw_request(self.client.base, "/api/models/select", {"file": OTHER},
                                              self.client.token)
            except (urllib.error.URLError, OSError) as exc:
                self.fail(f"the server dropped the connection instead of returning a JSON error: {exc!r}")
        self.assertGreaterEqual(status, 400)
        self.assertIn("error", json.loads(payload))


class SourceIsolationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "models"
        write_gguf(self.models / QWEN)
        self.client, self.store, self.catalog = start_app(self, self.root, self.models)
        self.client.call("/api/projects", {"code": "ALPHA", "title": "Alpha"})
        self.client.call("/api/projects", {"code": "BETA", "title": "Beta"})
        saved = self.client.call("/api/sources", {"project_code": "ALPHA", "name": "Notes.md",
                                                  "file_base64": b64encode(SECRET.encode()).decode()})
        self.source_id = saved["id"]

    def test_cross_project_and_odd_source_paths_do_not_leak(self):
        status, payload = raw_request(self.client.base, f"/api/project/ALPHA/source/{self.source_id}")
        self.assertEqual(status, 200)
        self.assertIn(SECRET, payload.decode())
        probes = [
            f"/api/project/BETA/source/{self.source_id}",
            f"/api/project/GENERAL/source/{self.source_id}",
            "/api/project/BETA/source/0",
            "/api/project/BETA/source/-1",
            "/api/project/BETA/source/1 OR 1=1",
            "/api/project/BETA/source/999999",
            f"/api/project/ALPHA%2FBETA/source/{self.source_id}",
            f"/api/project/ALPHA/source/{self.source_id}/extra",
            "/api/project//source/1",
            "/api/project/ALPHA/source/",
            "/api/project/BETA/source/01",
            "/api/project/BETA/source/1.0",
            "/api/project/BETA/source/%31",
        ]
        for path in probes:
            with self.subTest(path=path):
                status, payload = raw_request(self.client.base, path)
                self.assertNotEqual(status, 200, f"{path} must not return a source")
                self.assertNotIn(SECRET, payload.decode(errors="replace"))
        status, payload = raw_request(self.client.base, f"/api/project/ALPHA/source/{self.source_id}?x=1")
        self.assertEqual(status, 200, "a query string is ignored, and this is ALPHA's own source")
        self.assertIn(SECRET, payload.decode())

    def test_chat_and_model_routes_never_include_other_projects_source_text(self):
        self.client.call("/api/chat", {"project_code": "BETA", "prompt": "What do you know?"})
        self.assertNotIn(SECRET, json.dumps(FakeModel.observed[-1]))
        self.assertNotIn(SECRET, json.dumps(self.client.call("/api/models")))
        beta = self.client.call("/api/project/BETA")
        self.assertNotIn(SECRET, json.dumps(beta))
        self.assertEqual(beta["sources"], [])
        self.assertIn("BETA", FakeModel.observed[-1]["messages"][0]["content"])

    def test_source_get_requires_the_local_host_header(self):
        port = self.client.base.rsplit(":", 1)[1]
        connection = HTTPConnection("127.0.0.1", int(port), timeout=5)
        connection.request("GET", f"/api/project/ALPHA/source/{self.source_id}", headers={"Host": "evil.example"})
        response = connection.getresponse()
        body = response.read().decode(errors="replace")
        connection.close()
        self.assertEqual(response.status, 403)
        self.assertNotIn(SECRET, body)


class PreservedMemoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "models"
        write_gguf(self.models / QWEN, "qwen35", "Qwen3.5 4B")
        write_gguf(self.models / OTHER, "mistral3", "Ministral 3 8B")
        self.client, self.store, self.catalog = start_app(self, self.root, self.models)
        self.client.call("/api/models/folder", {"model_dir": str(self.models)})
        self.client.call("/api/projects", {"code": "MEM", "title": "Memory"})
        self.client.call("/api/instructions", {"project_code": "MEM", "instructions": "Synthetic instructions"})
        self.client.call("/api/ledger", {"project_code": "MEM", "status": "accepted", "body": "Synthetic accepted", "source": "Test"})
        self.client.call("/api/ledger", {"project_code": "MEM", "status": "held", "body": "Synthetic hold", "source": "Test"})
        self.client.call("/api/ledger", {"project_code": "MEM", "status": "proposed", "body": "Synthetic proposal", "source": ""})
        self.client.call("/api/sources", {"project_code": "MEM", "name": "S.md",
                                          "file_base64": b64encode(b"Synthetic source").decode()})
        self.client.call("/api/chat", {"project_code": "MEM", "prompt": "Hello"})
        self.db_path = self.root / "data" / "local-ai.sqlite3"

    def mem_entry(self, export):
        return next(p for p in export["projects"] if p["code"] == "MEM")

    def test_select_and_revert_leave_project_data_and_the_database_untouched(self):
        before_db = hashlib.sha256(self.db_path.read_bytes()).hexdigest()
        before = self.client.call("/api/project/MEM")
        before_export = self.client.call("/api/export")
        info = self.client.call("/api/models/select", {"file": OTHER})
        self.assertTrue(info["next_differs"])
        info = self.client.call("/api/models/revert", {})
        self.assertEqual(info["next"]["file"], QWEN)
        after_db = hashlib.sha256(self.db_path.read_bytes()).hexdigest()
        after = self.client.call("/api/project/MEM")
        after_export = self.client.call("/api/export")
        self.assertEqual(before_db, after_db, "model choice must never write to the SQLite database")
        self.assertEqual(before, after)
        self.assertEqual(self.mem_entry(before_export)["ledger"], self.mem_entry(after_export)["ledger"])
        self.assertEqual(self.mem_entry(before_export)["sources"], self.mem_entry(after_export)["sources"])

    def test_switching_models_adds_only_the_new_exchange(self):
        before = self.client.call("/api/project/MEM")
        info = self.client.call("/api/models/select", {"file": OTHER})
        self.assertEqual(info["next"]["file"], OTHER)
        FakeModel.model_id = OTHER
        reply = self.client.call("/api/chat", {"project_code": "MEM", "prompt": "On the other model"})
        self.assertEqual(reply["model"], OTHER)
        after = self.client.call("/api/project/MEM")
        self.assertEqual(before["project"], after["project"])
        self.assertEqual(before["ledger"], after["ledger"])
        self.assertEqual(before["sources"], after["sources"])
        self.assertEqual(before["messages"], after["messages"][:2])
        self.assertEqual(len(after["messages"]), 4)
        system = FakeModel.observed[-1]["messages"][0]["content"]
        self.assertIn("Synthetic accepted", system)
        self.assertIn("Synthetic hold", system)
        self.assertIn("Synthetic instructions", system)
        self.assertNotIn("Synthetic proposal", system)

    def test_blank_assistant_exchange_stays_saved_but_is_excluded_from_context(self):
        history = [
            {"role": "user", "content": "old failed question"},
            {"role": "assistant", "content": ""},
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old answer"},
        ]
        project = {"code": "MEM", "title": "Memory", "instructions": ""}
        context = build_context(project, [], history, "new question", "")
        roles = [(m["role"], m["content"]) for m in context[1:]]
        self.assertEqual(roles, [("user", "old question"), ("assistant", "old answer"), ("user", "new question")])


if __name__ == "__main__":
    unittest.main()
