"""The integrated one-click launcher (Start Jason Local AI.cmd) and disposable-data recovery.

A fake llama-server replaces the real runtime: subprocess.Popen is replaced by a
fake process, and a loopback HTTP server plays the model. Nothing here touches a
GPU, a real model or Jason's data.
"""

from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from zipfile import ZipFile

from local_ai import launcher
from local_ai.model import LocalModel
from local_ai.models import SETTINGS_FILE, ModelCatalog
from local_ai.server import make_server
from local_ai.storage import Store
from test_model_picker import OTHER, QWEN, write_gguf


class FakeLlama(BaseHTTPRequestHandler):
    alias = ""
    redirect_health = False
    completion = None
    redirect_target = ""
    key = ""     # set from the key the launcher passes, as llama.cpp's --api-key would

    def locked(self) -> bool:
        if FakeLlama.key and self.path != "/health" and self.headers.get("Authorization") != f"Bearer {FakeLlama.key}":
            raw = json.dumps({"error": {"code": 401, "message": "Invalid API Key", "type": "authentication_error"}}).encode()
            self.send_response(401)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return True
        return False

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.locked():
            return
        if self.path == "/health" and FakeLlama.redirect_health:
            self.send_response(302)
            self.send_header("Location", FakeLlama.redirect_target + "/health")
            self.end_headers()
        elif self.path == "/health":
            self.reply({"status": "ok"})
        else:
            self.reply({"data": [{"id": FakeLlama.alias}]})

    def do_POST(self):
        json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.locked():
            return
        choice = FakeLlama.completion or {"message": {"content": f"Reply from {FakeLlama.alias}."}, "finish_reason": "stop"}
        self.reply({"choices": [choice]})

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class RedirectTarget(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *_args):
        pass

    def do_GET(self):
        RedirectTarget.hits += 1
        raw = b'{"status": "ok"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class FakeProcess:
    """Plays llama-server: 'ready' loads, 'exit' crashes on load, 'redirect' never reports ready,
    'nokey' loads but ignores the key it was given (an old runtime)."""
    live = 0
    max_live = 0

    def __init__(self, command, behaviour, cwd, env=None):
        self.command, self.cwd, self.env = command, cwd, env or {}
        FakeLlama.key = "" if behaviour == "nokey" else self.env.get("LLAMA_API_KEY", "")
        self.returncode = None
        self.terminated = False
        FakeLlama.alias = command[command.index("--alias") + 1]
        FakeLlama.redirect_health = behaviour == "redirect"
        if behaviour == "exit":
            self.returncode = 1
        else:
            FakeProcess.live += 1
            FakeProcess.max_live = max(FakeProcess.max_live, FakeProcess.live)

    def poll(self):
        return self.returncode

    def terminate(self):
        if self.returncode is None:
            self.terminated = True
            self.returncode = 0
            FakeProcess.live -= 1

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.terminate()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def docx_bytes(text: str) -> bytes:
    document = BytesIO()
    with ZipFile(document, "w") as archive:
        archive.writestr("word/document.xml",
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return document.getvalue()


class Client:
    def __init__(self, base: str):
        self.base = base
        self.token = self.call("/api/bootstrap")["csrf_token"]

    def call(self, path, body=None, expected=200, test=None):
        request = urllib.request.Request(self.base + path, method="POST" if body is not None else "GET")
        if body is not None:
            request.data = json.dumps(body).encode()
            request.add_header("Content-Type", "application/json")
            request.add_header("X-LAI-Token", self.token)
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            if response.status != expected:
                raise AssertionError(f"{path}: expected {expected}, got {response.status}: {response.read()[:300]!r}")
            return json.loads(response.read())


class LauncherIntegrationTests(unittest.TestCase):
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
        behaviour = self.behaviour.get(alias, "ready")
        if callable(behaviour):
            behaviour = behaviour(command)
        process = FakeProcess(command, behaviour, cwd, env)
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

    def launched(self) -> list[str]:
        return [p.command[p.command.index("--alias") + 1] for p in self.processes]

    def test_one_click_start_keeps_appv3_flags_and_shows_the_running_name(self):
        seen = {}

        def during(client):
            seen["models"] = client.call("/api/models")
            seen["reply"] = client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Hello"})

        self.assertEqual(self.launch(during), 0)
        command = self.processes[0].command
        self.assertEqual(command[0], str(self.exe.resolve()))
        self.assertEqual(self.processes[0].cwd, self.exe.resolve().parent)
        for flag, value in (("--model", str(self.runtime / QWEN)), ("--host", "127.0.0.1"), ("--ctx-size", "4096"),
                            ("--device", "CUDA0"), ("--gpu-layers", "99"), ("--reasoning", "off"), ("--alias", QWEN)):
            self.assertEqual(command[command.index(flag) + 1], value, flag)
        self.assertEqual(self.opened, [f"http://127.0.0.1:{launcher.APP_PORT}/"])
        self.assertEqual(seen["models"]["running"]["label"], QWEN)
        self.assertEqual(seen["models"]["next"]["file"], QWEN)
        self.assertEqual((seen["reply"]["answer"], seen["reply"]["model"]), (f"Reply from {QWEN}.", QWEN))
        self.assertTrue(self.processes[0].terminated, "the model must stop when the app stops")
        self.assertEqual(FakeProcess.live, 0)
        self.assertEqual(self.catalog.load()["last_launch"]["status"], "ready")

    def test_changed_choice_applies_on_relaunch_and_switches_back_with_data_intact(self):
        def first(client):
            client.call("/api/projects", {"code": "BTS", "title": "Before the Story"})
            client.call("/api/ledger", {"project_code": "BTS", "status": "accepted", "body": "Synthetic decision", "source": "Test"})
            client.call("/api/sources", {"project_code": "BTS", "name": "Notes.md",
                                         "file_base64": b64encode(b"Synthetic note").decode()})
            client.call("/api/chat", {"project_code": "BTS", "prompt": "First"})
            info = client.call("/api/models/select", {"file": OTHER})
            self.assertEqual(info["running"]["file"], QWEN)
            self.assertTrue(info["next_differs"])
            self.snapshot = client.call("/api/project/BTS")

        def second(client):
            info = client.call("/api/models")
            self.assertEqual(info["running"]["label"], OTHER)
            self.assertEqual(info["revert_to"], QWEN)
            reply = client.call("/api/chat", {"project_code": "BTS", "prompt": "Second"})
            self.assertEqual(reply["model"], OTHER)
            client.call("/api/models/revert", {})

        def third(client):
            self.assertEqual(client.call("/api/models")["running"]["label"], QWEN)
            client.call("/api/chat", {"project_code": "BTS", "prompt": "Third"})
            self.final = client.call("/api/project/BTS")

        for during in (first, second, third):
            self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN, OTHER, QWEN])
        self.assertEqual(FakeProcess.max_live, 1, "never two model servers at once")
        self.assertEqual(self.final["project"], self.snapshot["project"])
        self.assertEqual(self.final["ledger"], self.snapshot["ledger"])
        self.assertEqual(self.final["sources"], self.snapshot["sources"])
        self.assertEqual(self.final["messages"][:2], self.snapshot["messages"])
        self.assertEqual(len(self.final["messages"]), 6)

    def test_failed_load_recovers_to_the_prior_working_model(self):
        self.catalog.mark_working(QWEN)
        self.catalog.update(next_model=OTHER)
        self.behaviour[OTHER] = "exit"
        self.assertEqual(self.launch(lambda client: client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Hi"})), 0)
        self.assertEqual(self.launched(), [OTHER, QWEN])
        self.assertEqual(FakeProcess.max_live, 1)
        settings = self.catalog.load()
        self.assertEqual(settings["next_model"], QWEN)
        self.assertEqual(settings["last_working"], QWEN)
        self.assertEqual(settings["last_launch"]["status"], "ready")

    def test_redirecting_readiness_check_is_refused_and_recovers(self):
        target = ThreadingHTTPServer(("127.0.0.1", 0), RedirectTarget)
        threading.Thread(target=target.serve_forever, daemon=True).start()
        self.addCleanup(target.server_close)
        self.addCleanup(target.shutdown)
        RedirectTarget.hits = 0
        FakeLlama.redirect_target = f"http://127.0.0.1:{target.server_port}"
        self.catalog.mark_working(QWEN)
        self.catalog.update(next_model=OTHER)
        self.behaviour[OTHER] = "redirect"
        self.assertEqual(self.launch(), 0)
        self.assertEqual(self.launched(), [OTHER, QWEN])
        self.assertTrue(self.processes[0].terminated, "a model that never became ready must be stopped")
        self.assertEqual(RedirectTarget.hits, 0, "the readiness check followed a redirect")
        self.assertEqual(self.catalog.load()["last_launch"]["model"], QWEN)

    def test_empty_completion_through_the_launched_app_saves_nothing(self):
        def during(client):
            FakeLlama.completion = {"message": {"content": ""}, "finish_reason": "length"}
            error = client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Hi"}, expected=503)
            self.assertIn("output limit", error["error"])
            self.assertEqual(client.call("/api/project/GENERAL")["messages"], [])
            FakeLlama.completion = {"message": {"content": None, "reasoning_content": "thinking"}, "finish_reason": "stop"}
            error = client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Hi"}, expected=503)
            self.assertIn("empty reply", error["error"])
            self.assertEqual(client.call("/api/project/GENERAL")["messages"], [])

        self.assertEqual(self.launch(during), 0)

    def test_chosen_working_memory_is_used_at_launch(self):
        self.catalog.set_context(8192)
        self.assertEqual(self.launch(), 0)
        command = self.processes[0].command
        self.assertEqual(command[command.index("--ctx-size") + 1], "8192")
        self.assertEqual(self.catalog.context_choice(), 8192)

    def test_larger_working_memory_that_will_not_load_returns_to_standard_on_the_same_model(self):
        self.catalog.set_context(16384)
        self.behaviour[QWEN] = lambda command: "ready" if command[command.index("--ctx-size") + 1] == "4096" else "exit"
        with mock.patch("builtins.input", side_effect=AssertionError("no question should be asked")):
            self.assertEqual(self.launch(), 0)
        self.assertEqual(self.launched(), [QWEN, QWEN])
        sizes = [p.command[p.command.index("--ctx-size") + 1] for p in self.processes]
        self.assertEqual(sizes, ["16384", "4096"])
        self.assertEqual(self.catalog.context_choice(), 4096)
        self.assertEqual(FakeProcess.max_live, 1)
        self.assertEqual(self.catalog.load()["last_launch"]["status"], "ready")

    def wait_switch(self, client, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            info = client.call("/api/models")
            if info["switch"]["state"] != "switching":
                return info
            time.sleep(0.05)
        self.fail("the model switch never finished")

    def test_switch_now_changes_the_running_model_without_a_restart_and_keeps_data(self):
        def during(client):
            client.call("/api/projects", {"code": "BTS", "title": "Before the Story"})
            client.call("/api/ledger", {"project_code": "BTS", "status": "accepted", "body": "Synthetic decision", "source": "Test"})
            client.call("/api/sources", {"project_code": "BTS", "name": "Notes.md",
                                         "file_base64": b64encode(b"Synthetic note").decode()})
            client.call("/api/chat", {"project_code": "BTS", "prompt": "First"})
            before = client.call("/api/project/BTS")
            self.assertTrue(client.call("/api/models")["can_switch"])
            self.assertEqual(client.call("/api/models/switch", {"file": OTHER})["switch"]["state"], "switching")
            info = self.wait_switch(client)
            self.assertEqual(info["switch"]["state"], "ready")
            self.assertEqual(info["running"]["label"], OTHER)
            self.assertEqual(info["next"]["file"], OTHER)
            self.assertEqual(info["revert_to"], QWEN)
            self.assertEqual(client.call("/api/chat", {"project_code": "BTS", "prompt": "Second"})["model"], OTHER)
            after = client.call("/api/project/BTS")
            self.assertEqual((after["project"], after["ledger"], after["sources"]),
                             (before["project"], before["ledger"], before["sources"]))
            self.assertEqual(after["messages"][:2], before["messages"])
            self.assertEqual(len(after["messages"]), 4)

        self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN, OTHER])
        self.assertTrue(self.processes[0].terminated, "the old model is stopped before the new one starts")
        self.assertEqual(FakeProcess.max_live, 1, "never two model servers at once")
        self.assertEqual(FakeProcess.live, 0, "the switched-to model stops when the app stops")
        settings = self.catalog.load()
        self.assertEqual((settings["next_model"], settings["last_working"], settings["launched_model"]), (OTHER, OTHER, OTHER))

    def test_switch_to_a_model_that_fails_restarts_the_previous_one(self):
        self.behaviour[OTHER] = "exit"

        def during(client):
            client.call("/api/models/switch", {"file": OTHER})
            info = self.wait_switch(client)
            self.assertEqual(info["switch"]["state"], "failed")
            self.assertIn(f"{QWEN} is running again", info["switch"]["message"])
            self.assertEqual(info["running"]["label"], QWEN)
            self.assertEqual(info["next"]["file"], QWEN)
            self.assertEqual(client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Still there?"})["model"], QWEN)

        self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN, OTHER, QWEN])
        self.assertEqual((FakeProcess.max_live, FakeProcess.live), (1, 0))

    def test_switch_with_a_larger_working_memory_that_fails_uses_standard(self):
        self.behaviour[OTHER] = lambda command: "ready" if command[command.index("--ctx-size") + 1] == "4096" else "exit"

        def during(client):
            client.call("/api/models/context", {"ctx_size": 8192})
            client.call("/api/models/switch", {"file": OTHER})
            info = self.wait_switch(client)
            self.assertEqual((info["switch"]["state"], info["running"]["label"], info["context_next"]), ("ready", OTHER, 4096))

        self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN, OTHER, OTHER])
        self.assertEqual(FakeProcess.max_live, 1)

    def test_a_second_switch_is_refused_while_one_is_in_progress(self):
        self.behaviour[OTHER] = "redirect"      # never reports ready

        def during(client):
            client.call("/api/models/switch", {"file": OTHER})
            error = client.call("/api/models/switch", {"file": QWEN}, expected=400)
            self.assertIn("already in progress", error["error"])
            error = client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Hello"}, expected=503)
            self.assertIn("being switched", error["error"])
            info = self.wait_switch(client)
            self.assertEqual((info["switch"]["state"], info["running"]["label"]), ("failed", QWEN))

        self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN, OTHER, QWEN])
        self.assertEqual((FakeProcess.max_live, FakeProcess.live), (1, 0))

    def test_a_model_that_died_can_be_started_again_from_the_app(self):
        def during(client):
            self.processes[0].returncode = 1       # the model crashed
            FakeProcess.live -= 1
            client.call("/api/models/switch", {"file": QWEN})
            info = self.wait_switch(client)
            self.assertEqual((info["switch"]["state"], info["running"]["label"]), ("ready", QWEN))

        self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN, QWEN])
        self.assertEqual((FakeProcess.max_live, FakeProcess.live), (1, 0))

    def test_switching_is_off_when_lai_model_file_pins_the_model(self):
        def during(client):
            self.assertFalse(client.call("/api/models")["can_switch"])
            error = client.call("/api/models/switch", {"file": OTHER}, expected=400)
            self.assertIn("LAI_MODEL_FILE", error["error"])

        with mock.patch.dict(os.environ, {"LAI_MODEL_FILE": str(self.runtime / QWEN)}):
            self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN])

    def test_unusable_files_cannot_be_switched_to(self):
        write_gguf(self.runtime / "Broken.gguf", truncate=True)

        def during(client):
            for name in ("Broken.gguf", "Missing.gguf", "../escape.gguf", ""):
                client.call("/api/models/switch", {"file": name}, expected=400)
            self.assertEqual(client.call("/api/models")["switch"]["state"], "idle")

        self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launched(), [QWEN])

    def test_closing_the_app_during_a_switch_leaves_no_model_running(self):
        self.behaviour[OTHER] = "redirect"      # still loading when the app closes
        runners = []
        real_runner = launcher.ModelRunner

        def capture(*args):
            runners.append(real_runner(*args))
            return runners[-1]

        with mock.patch.object(launcher, "ModelRunner", side_effect=capture):
            self.assertEqual(self.launch(lambda client: client.call("/api/models/switch", {"file": OTHER})), 0)
        runners[0].thread.join(10)
        self.assertFalse(runners[0].thread.is_alive())
        self.assertEqual(self.launched(), [QWEN, OTHER], "nothing may be started after the app has closed")
        self.assertEqual(FakeProcess.live, 0)
        self.assertEqual(runners[0].status()["state"], "failed")

    def test_missing_choice_offers_last_working_before_starting_anything(self):
        self.catalog.mark_working(QWEN)
        self.catalog.update(next_model="Deleted.gguf")
        self.assertEqual(self.launch(), 0)
        self.assertEqual(self.launched(), [QWEN])

    def test_a_usable_model_is_offered_when_none_has_worked_before(self):
        self.catalog.update(next_model="Deleted.gguf")
        self.assertEqual(self.launch(), 0)
        self.assertEqual(len(self.launched()), 1)

    def test_a_broken_model_does_not_shrink_the_others_working_memory(self):
        self.catalog.mark_working(QWEN)
        self.catalog.set_context(16384)
        self.catalog.update(next_model=OTHER)
        self.behaviour[OTHER] = "exit"
        self.assertEqual(self.launch(), 0)
        self.assertEqual(self.launched(), [OTHER, OTHER, QWEN])
        self.assertEqual(self.catalog.context_choice(), 16384)
        catalog = ModelCatalog(self.data / SETTINGS_FILE, self.runtime)
        runner = launcher.ModelRunner(self.exe, catalog, "http://127.0.0.1:1", "key")
        runner.name, started = QWEN, []

        def start(name, _path, size):
            started.append((name, size))
            if name == OTHER:
                raise RuntimeError("cannot load")

        with mock.patch.object(runner, "start", side_effect=start), mock.patch.object(runner, "stop_model"):
            runner._switch_lock.acquire()
            runner._switch(OTHER)
        self.assertEqual(started, [(OTHER, 16384), (OTHER, 4096), (QWEN, 16384)])
        self.assertEqual(catalog.context_choice(), 16384)

    def test_a_working_memory_choice_made_during_the_retry_is_kept(self):
        self.catalog.set_context(16384)
        runner = launcher.ModelRunner(self.exe, self.catalog, "http://127.0.0.1:1", "key")

        def start(_name, _path, size):
            if size == 16384:
                raise RuntimeError("too large")
            self.catalog.set_context(8192)

        with mock.patch.object(runner, "start", side_effect=start):
            self.assertEqual(runner._load(QWEN), "")
        self.assertEqual(self.catalog.context_choice(), 8192)

    @unittest.skipUnless(os.name == "nt", "Windows treats capital and small letters in file names alike")
    def test_the_broken_model_is_not_offered_again_in_other_letters(self):
        with mock.patch.object(launcher, "_ask", return_value=""):
            self.assertRaisesRegex(RuntimeError, "No other usable", launcher.offer_fallback, self.catalog, QWEN.upper(), {OTHER})

    def test_a_second_start_says_it_may_already_be_open(self):
        import contextlib
        said = StringIO()
        with mock.patch.object(launcher, "port_in_use", return_value=True), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            self.assertNotEqual(launcher.main(), 0)
        self.assertIn("may already be open", said.getvalue())

    def test_no_working_fallback_fails_clearly(self):
        self.catalog.update(next_model=OTHER)
        self.behaviour[OTHER] = "exit"
        (self.runtime / QWEN).unlink()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.launch(), 1)
        printed = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn("No other usable model", printed)
        self.assertEqual(FakeProcess.live, 0)
        self.assertEqual(self.opened, [])

    # ---- the model's per-launch key (LAI PROMPTv13) ----
    def test_the_model_gets_a_fresh_key_that_never_leaves_the_app(self):
        seen = []

        def during(client):
            client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Hello"})   # the app's own key works
            seen.extend(json.dumps(client.call(path)) for path in
                        ("/api/bootstrap", "/api/models", "/api/project/GENERAL", "/api/export"))
            for path in ("/", "/app.js"):
                with urllib.request.urlopen(client.base + path, timeout=5) as page:
                    seen.append(page.read().decode("utf-8"))
            for headers in ({}, {"Authorization": "Bearer wrong-key"}):   # what an unrelated web page could send
                request = urllib.request.Request(f"http://127.0.0.1:{launcher.MODEL_PORT}/v1/chat/completions",
                                                 data=b'{"messages": []}', headers=headers, method="POST")
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    urllib.request.urlopen(request, timeout=5)
                self.assertEqual(refused.exception.code, 401)
                refused.exception.close()

        self.assertEqual(self.launch(during), 0)
        self.assertEqual(self.launch(), 0)
        first, second = (process.env["LLAMA_API_KEY"] for process in self.processes)
        self.assertGreaterEqual(len(first), 40)
        self.assertNotEqual(first, second, "every launch gets a new key")
        self.assertNotIn(first, " ".join(self.processes[0].command), "never on the command line")
        self.assertNotIn("LLAMA_ARG_API_KEY_FILE", self.processes[0].env)
        self.assertNotEqual(os.environ.get("LLAMA_API_KEY"), first, "never in the app's own environment")
        self.assertTrue(all(first not in text for text in seen), "never in anything the browser can read")
        for path in self.data.rglob("*"):
            if path.is_file():
                self.assertNotIn(first.encode(), path.read_bytes(), f"never saved: {path.name}")

    def test_a_runtime_that_ignores_the_key_is_stopped_and_not_used(self):
        self.behaviour = {QWEN: "nokey", OTHER: "nokey"}
        self.catalog.update(next_model=QWEN, last_working=OTHER)
        self.catalog.mark_working(OTHER)
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.opened, [], "the app must not open on an unprotected model")
        self.assertEqual(FakeProcess.live, 0, "every unprotected model process is stopped")
        self.assertIn("not protected", self.catalog.load()["last_launch"]["message"])

    def test_a_switch_to_an_unprotected_runtime_goes_back_to_the_protected_model(self):
        self.behaviour = {OTHER: "nokey"}

        def during(client):
            client.call("/api/models/switch", {"file": OTHER})
            info = self.wait_switch(client)
            self.assertEqual(info["switch"]["state"], "failed")
            self.assertIn("not protected", info["switch"]["message"])
            self.assertEqual(info["running"]["label"], QWEN)
            client.call("/api/chat", {"project_code": "GENERAL", "prompt": "Still protected?"})

        self.assertEqual(self.launch(during), 0)
        keys = {process.env["LLAMA_API_KEY"] for process in self.processes}
        self.assertEqual(len(keys), 1, "a switch within one launch keeps that launch's key")
        self.assertEqual(FakeProcess.live, 0)

    def test_refuses_a_second_model_server(self):
        with mock.patch.object(launcher, "port_in_use", return_value=True):
            self.assertEqual(self.launch(), 1)
        self.assertEqual(self.processes, [])

    def test_appv3_environment_names_take_precedence(self):
        other_exe = self.root / "custom" / "llama-server.exe"
        other_exe.parent.mkdir()
        other_exe.write_bytes(b"fake")
        self.catalog.update(next_model=QWEN)
        seen = {}
        with mock.patch.dict(os.environ, {"LAI_SERVER_EXE": str(other_exe), "LAI_MODEL_FILE": str(self.runtime / OTHER)}):
            self.assertEqual(self.launch(lambda client: seen.update(client.call("/api/models"))), 0)
        self.assertEqual(self.processes[0].command[0], str(other_exe.resolve()))
        self.assertEqual(self.launched(), [OTHER])
        self.assertEqual(seen["running"]["label"], OTHER)
        self.assertIn(OTHER, seen["override_path"])
        self.assertEqual(launcher.model_files(), (self.exe.resolve(), self.runtime / QWEN))


class DisposableDataTests(unittest.TestCase):
    """Old-database upgrade, document import, isolation, memory, chats and copy-to-new-folder recovery."""

    OLD_SCHEMA = """
        CREATE TABLE projects (code TEXT PRIMARY KEY, title TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '',
                               created_at TEXT NOT NULL);
        CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code),
                             status TEXT NOT NULL CHECK(status IN ('accepted','held','proposed','superseded')),
                             body TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL REFERENCES projects(code),
                               role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL,
                               created_at TEXT NOT NULL);
        INSERT INTO projects VALUES ('GENERAL','General','','2026-11-01T00:00:00+00:00');
        INSERT INTO projects VALUES ('OLD','Old project','Old instructions','2026-11-01T00:00:00+00:00');
        INSERT INTO ledger(project_code,status,body,source,created_at)
            VALUES ('OLD','held','Synthetic old hold','Jason test','2026-11-01T00:00:00+00:00');
        INSERT INTO messages(project_code,role,content,created_at) VALUES
            ('OLD','user','Old failed question','2026-11-01T00:00:00+00:00'),
            ('OLD','assistant','','2026-11-01T00:00:00+00:00'),
            ('OLD','user','Old question','2026-11-01T00:00:01+00:00'),
            ('OLD','assistant','Old answer','2026-11-01T00:00:01+00:00');
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.old_dir = self.root / "old-data"
        self.old_dir.mkdir()
        db = sqlite3.connect(self.old_dir / "local-ai.sqlite3")
        db.executescript(self.OLD_SCHEMA)
        db.close()
        self.models = self.root / "models"
        write_gguf(self.models / QWEN, "qwen35", "Qwen3.5 4B")
        FakeLlama.alias, FakeLlama.redirect_health, FakeLlama.completion = QWEN, False, None
        FakeLlama.key = ""     # a key left by an earlier test must not lock this one
        self.llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
        threading.Thread(target=self.llama.serve_forever, daemon=True).start()
        self.addCleanup(self.llama.server_close)
        self.addCleanup(self.llama.shutdown)

    def start_app(self, data_dir: Path) -> Client:
        store = Store(data_dir / "local-ai.sqlite3")
        catalog = ModelCatalog(data_dir / SETTINGS_FILE, self.models)
        app = make_server(store, LocalModel(f"http://127.0.0.1:{self.llama.server_port}", timeout=3), 0, catalog)
        threading.Thread(target=app.serve_forever, daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        return Client(f"http://127.0.0.1:{app.server_port}")

    def test_upgrade_import_isolation_memory_chats_and_recovery(self):
        client = self.start_app(self.old_dir)
        old = client.call("/api/project/OLD")
        self.assertEqual(old["project"]["instructions"], "Old instructions")
        self.assertEqual([m["content"] for m in old["messages"]], ["Old failed question", "", "Old question", "Old answer"])
        self.assertEqual(old["sources"], [])

        client.call("/api/projects", {"code": "OTHER", "title": "Other project"})
        files = {"Chapter.docx": docx_bytes("Synthetic Word text"), "Notes.txt": b"Synthetic plain text",
                 "Plan.md": "# Synthetic Markdown\n\nCafé line".encode()}
        saved = {name: client.call("/api/sources", {"project_code": "OLD", "name": name,
                                                    "file_base64": b64encode(raw).decode()}) for name, raw in files.items()}
        bodies = {name: client.call(f"/api/project/OLD/source/{item['id']}")["body"] for name, item in saved.items()}
        self.assertEqual(bodies, {"Chapter.docx": "Synthetic Word text", "Notes.txt": "Synthetic plain text",
                                  "Plan.md": "# Synthetic Markdown\n\nCafé line"})
        self.assertEqual(client.call("/api/project/OTHER")["sources"], [])
        for item in saved.values():
            client.call(f"/api/project/OTHER/source/{item['id']}", expected=404)
        self.assertEqual(len(client.call("/api/project/OLD")["ledger"]), 1, "importing must not add memory")

        client.call("/api/ledger", {"project_code": "OLD", "status": "proposed", "body": "Synthetic proposal", "source": "Plan.md"})
        client.call("/api/ledger", {"project_code": "OLD", "status": "accepted", "body": "Synthetic accepted fact",
                                    "source": f"Plan.md (saved source #{saved['Plan.md']['id']})"})
        client.call("/api/chat", {"project_code": "OLD", "prompt": "New question",
                                  "evidence": "Source: Notes.txt\nSynthetic plain text"})
        client.call("/api/models/select", {"file": QWEN})
        before = client.call("/api/project/OLD")
        export_before = client.call("/api/export")
        self.assertEqual(len(before["messages"]), 6)
        self.assertIn("Synthetic plain text", before["messages"][4]["content"])

        # Recovery: copy the database and model choice to a new data folder.
        new_dir = self.root / "new-data"
        new_dir.mkdir()
        for name in ("local-ai.sqlite3", SETTINGS_FILE):
            shutil.copy2(self.old_dir / name, new_dir / name)
        restored = self.start_app(new_dir)
        after = restored.call("/api/project/OLD")
        self.assertEqual(after, before)
        export_after = restored.call("/api/export")
        self.assertEqual(export_after["projects"], export_before["projects"])
        self.assertEqual(restored.call("/api/models")["next"]["file"], QWEN)
        self.assertEqual(restored.call("/api/project/OTHER")["sources"], [])


if __name__ == "__main__":
    unittest.main()
