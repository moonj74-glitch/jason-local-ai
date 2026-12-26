"""Start the installed Windows model runtime and the app from one launcher.

Used by "Start Jason Local AI.cmd". Starts the chosen model (the app's Model
setting), waits for it to report ready, serves the app on 127.0.0.1:8766, opens
the browser and stops the model when the app stops. If the chosen model is
missing, unusable or fails to load, it offers the most recent other model that
worked. While the app runs, it can switch to another installed model without a
restart: the old model is stopped first, and if the new one fails to load, the
previous one is started again.

Paths, in order of precedence:
  llama-server.exe: LAI_SERVER_EXE, else the single extracted CUDA build
                    llama-*-bin-win-cuda-*-x64 in the runtime folder.
  model file:       LAI_MODEL_FILE (the app's choice is then ignored and the
                    app shows a warning), else the choice saved in the app,
                    else Qwen3.5-4B-Q4_K_M.gguf in the model folder.
  runtime folder:   LAI_RUNTIME_DIR, else Desktop\\LOCAL AI.
  model folder:     the folder saved in the app, else the runtime folder.
"""

import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser

from .model import LocalModel, ModelUnavailable
from .models import CONTEXT_SIZES, SETTINGS_FILE, ModelCatalog, ModelChoiceError, default_runtime_dir
from .server import default_data_dir, make_server
from .storage import Store


HOST = "127.0.0.1"
MODEL_PORT = 8080
APP_PORT = 8766  # 8765 is Book Command Center, so both can be open
# A cold first start on Jason's laptop took over 90 s (about 60 s before loading began); a warm start took 11 s.
# A crashed llama.cpp is still reported at once, so this only bounds a start that is slow or hung.
READY_SECONDS = 300
STOP_SECONDS = 15


def server_executable() -> Path:
    folder = default_runtime_dir()
    server_override = os.getenv("LAI_SERVER_EXE")
    if server_override:
        executable = Path(server_override).expanduser().resolve()
    else:
        candidates = list(folder.glob("llama-*-bin-win-cuda-*-x64/llama-server.exe"))
        if len(candidates) != 1:
            raise ValueError(f"Expected one extracted CUDA llama.cpp folder in {folder}. "
                             "Set LAI_SERVER_EXE to choose the exact executable.")
        executable = candidates[0].resolve()
    if not executable.is_file():
        raise ValueError(f"Required local file missing: {executable}")
    return executable


def model_files() -> tuple[Path, Path]:
    """APPv3 entry point kept for compatibility: (llama-server.exe, model file)."""
    executable = server_executable()
    catalog = ModelCatalog(default_data_dir() / SETTINGS_FILE, default_runtime_dir())
    _name, model = choose_model(catalog, interactive=False)
    return executable, model


def build_command(executable: Path, model_path: Path, alias: str, ctx_size: int = CONTEXT_SIZES[0]) -> list[str]:
    # APPv3's verified flags for the RTX 4070 and Qwen direct answers, unchanged for every model.
    # --alias makes /v1/models report the file name, so the app shows exactly what is running.
    # --ctx-size is 4096 unless a larger working memory was chosen in the app.
    return [str(executable), "--model", str(model_path), "--alias", alias, "--host", HOST,
            "--port", str(MODEL_PORT), "--ctx-size", str(ctx_size), "--device", "CUDA0",
            "--gpu-layers", "99", "--reasoning", "off"]


def new_api_key() -> str:
    """A fresh key for each launch: other programs and web pages on this computer cannot use the model without it."""
    return secrets.token_urlsafe(32)


def start_process(command: list[str], executable: Path, api_key: str, **options) -> subprocess.Popen:
    # The key reaches llama-server through its own environment only (LLAMA_API_KEY, from b12211's --help):
    # never the command line, which other programs can list, and never a file or a lasting setting.
    env = dict(os.environ, LLAMA_API_KEY=api_key)
    env.pop("LLAMA_ARG_API_KEY_FILE", None)     # an inherited key file would add keys the app does not hold
    return subprocess.Popen(command, cwd=executable.parent, env=env, **options)


def wait_for_model(process: subprocess.Popen, model: LocalModel) -> None:
    # LocalModel refuses redirects and proxies, so a redirecting /health never counts as ready.
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"llama.cpp exited with code {process.returncode}. Check the model log above.")
        try:
            if model.is_ready() and process.poll() is None:
                break
        except ModelUnavailable:
            pass
        time.sleep(0.25)
    else:
        raise RuntimeError(f"llama.cpp did not report ready within {READY_SECONDS} seconds. Check the model log above.")
    # Never run unprotected: a runtime that ignored the key, or another server on the port, fails the start.
    try:
        protected = model.refuses_without_key()
    except ModelUnavailable as exc:
        raise RuntimeError(f"The model server stopped answering after it was ready: {exc}") from exc
    if not protected:
        raise RuntimeError("The model server answered a request without the app's key, so it is not protected "
                           "from other programs and web pages. It was not used.")


def stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=STOP_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class ModelRunner:
    """Owns the llama-server process. One model at a time; never two."""

    def __init__(self, executable: Path, catalog: ModelCatalog, model_url: str, api_key: str):
        self.executable, self.catalog, self.model_url, self.api_key = executable, catalog, model_url, api_key
        self.process: subprocess.Popen | None = None
        self.name = ""
        self.closed = False
        self._lock = threading.Lock()          # guards process, name and closed
        self._switch_lock = threading.Lock()   # held for the whole of one switch
        self._state = {"state": "idle", "target": "", "message": "", "at": ""}
        self.thread: threading.Thread | None = None

    def available(self) -> bool:
        # LAI_MODEL_FILE pins the model for this session, so in-app switching is off.
        return not os.getenv("LAI_MODEL_FILE", "").strip()

    @property
    def switching(self) -> bool:
        return self._state["state"] == "switching"

    def status(self) -> dict:
        return dict(self._state)

    def _set(self, state: str, target: str, message: str) -> None:
        self._state = {"state": state, "target": target, "message": message, "at": stamp()}

    def start(self, name: str, model_path: Path, ctx_size: int) -> None:
        """Start one model and wait until it is ready. On any failure no process is left running."""
        with self._lock:
            if self.closed:
                raise RuntimeError("Jason Local AI is shutting down.")
            process = start_process(build_command(self.executable, model_path, name, ctx_size), self.executable,
                                    self.api_key)
            self.process, self.name = process, name    # registered at once, so close() can always stop it
        try:
            wait_for_model(process, LocalModel(self.model_url, timeout=1, api_key=self.api_key))
        except BaseException:
            self._stop(process)
            raise

    def _stop(self, process: subprocess.Popen | None) -> None:
        if process is None:
            return
        stop(process)
        with self._lock:
            if self.process is process:
                self.process, self.name = None, ""

    def stop_model(self) -> None:
        with self._lock:
            process = self.process
        self._stop(process)

    def close(self) -> None:
        """Stop the model for good. A switch still in progress cannot start another one."""
        with self._lock:
            self.closed = True
            process, self.process, self.name = self.process, None, ""
        if process is not None:
            stop(process)

    def request_switch(self, name: str) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ModelChoiceError("Choose an installed model.")
        name = name.strip()
        entry = self.catalog.describe_file(name)
        if entry["problem"]:
            raise ModelChoiceError(f"{entry['label'] or name} {entry['problem']}")
        if not self._switch_lock.acquire(blocking=False):
            raise ModelChoiceError("A model switch is already in progress.")
        self._set("switching", name, f"Starting {Path(name).name}. This can take a minute.")
        self.thread = threading.Thread(target=self._switch, args=(name,), daemon=True)
        self.thread.start()

    def _load(self, name: str) -> str:
        """Start `name`, returning '' on success or the reason it failed. Falls back to standard working memory."""
        path = self.catalog.resolve(name)
        ctx_size = self.catalog.context_choice()
        self.catalog.update(launched_model=name, last_launch={"model": name, "status": "starting", "at": stamp()})
        try:
            self.start(name, path, ctx_size)
        except RuntimeError as first:
            if ctx_size == CONTEXT_SIZES[0] or self.closed:
                return str(first)
            try:
                self.start(name, path, CONTEXT_SIZES[0])
            except RuntimeError as second:
                return str(second)
            if self.catalog.context_choice() == ctx_size:   # a choice made while it loaded is kept
                self.catalog.set_context(CONTEXT_SIZES[0])     # only now: a broken model must not shrink the others
        self.catalog.mark_working(name)
        self.catalog.update(next_model=name, last_launch={"model": name, "status": "ready", "at": stamp()})
        return ""

    def _switch(self, name: str) -> None:
        previous = self.name
        label = Path(name).name
        try:
            self.stop_model()
            deadline = time.monotonic() + 10
            while port_in_use(MODEL_PORT) and time.monotonic() < deadline:
                time.sleep(0.1)     # the old model must release the port and the GPU first
            reason = self._load(name)
            if not reason:
                print(f"Switched to {label}.", flush=True)
                self._set("ready", name, f"{label} is running.")
                return
            self.catalog.update(last_launch={"model": name, "status": "failed", "at": stamp(), "message": reason})
            print(f"{label} did not start: {reason}", flush=True)
            if self.closed:
                self._set("failed", name, "Jason Local AI is shutting down.")
            elif previous and previous != name and not self.catalog.describe_file(previous)["problem"]:
                back = self._load(previous)
                if not back:
                    print(f"Switched back. {Path(previous).name} is running again.", flush=True)
                    self._set("failed", name, f"{label} did not start, so {Path(previous).name} is running again. "
                                              f"Reason: {reason}")
                else:
                    self._set("failed", name, f"{label} did not start, and {Path(previous).name} could not be "
                                              f"restarted ({back}). No model is running. Choose a model to start it.")
            else:
                self._set("failed", name, f"{label} did not start. No model is running. Reason: {reason}")
        except (OSError, ValueError) as exc:
            self._set("failed", name, f"The switch to {label} could not finish: {exc}")
        finally:
            self._switch_lock.release()


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def offer_fallback(catalog: ModelCatalog, failed: str, tried: set[str]) -> str:
    """Offer the most recent other working model, or else any usable one in the folder; returns its name or raises RuntimeError."""
    data = catalog.load()
    out = {os.path.normcase(name) for name in (failed, *tried)}      # Windows opens QWEN.gguf and qwen.gguf as one file
    target = next((name for name in catalog.working_history(data)
                   if os.path.normcase(name) not in out and not catalog.describe_file(name, data)["problem"]), "")
    kind = "the last working model"
    if not target:
        kind = "another model in your folder"
        target = next((entry["file"] for entry in catalog.installed(data)
                       if os.path.normcase(entry["file"]) not in out and not entry["problem"]), "")
    if not target:
        raise RuntimeError(f"No other usable model was found in {catalog.model_dir(data)}. "
                           "Put a model file (.gguf) there, or set LAI_MODEL_FILE, and start again.")
    answer = _ask(f"Press Enter to start {kind}, {Path(target).name}, instead, or type Q to quit: ")
    if answer.lower() == "q":
        raise KeyboardInterrupt
    catalog.update(next_model=target)
    print(f"Switched back. {Path(target).name} is now the chosen model.", flush=True)
    return target


def choose_model(catalog: ModelCatalog, tried: set[str] | None = None, interactive: bool = True) -> tuple[str, Path]:
    """Returns (name for the app, full path). LAI_MODEL_FILE wins over the app's choice."""
    override = os.getenv("LAI_MODEL_FILE", "").strip()
    if override:
        path = Path(override).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"Required local file missing: {path}")
        print(f"LAI_MODEL_FILE is set, so the app's Model choice is not used: {path}", flush=True)
        return path.name, path
    tried = tried if tried is not None else set()
    name = catalog.next_choice()
    while True:
        entry = catalog.describe_file(name)
        if not entry["problem"]:
            if entry["warning"]:
                print(f"Note: {entry['label']} {entry['warning']}", flush=True)
            return name, catalog.resolve(name)
        message = f"Can't start {entry['label'] or name}: it {entry['problem']}"
        if not interactive:
            raise ValueError(message)
        print(message, flush=True)
        tried.add(name)
        name = offer_fallback(catalog, name, tried)


def port_in_use(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((HOST, port)) == 0


def serve(app) -> None:
    app.serve_forever()


def stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def main() -> int:
    runner = None
    try:
        if port_in_use(MODEL_PORT):
            if port_in_use(APP_PORT):
                raise RuntimeError("Jason Local AI may already be open. Look for its window, or its tab in your browser.")
            raise RuntimeError(f"Port {MODEL_PORT} is already in use. Close the previous model-server window and try again.")
        executable = server_executable()
        model_url = f"http://{HOST}:{MODEL_PORT}"
        browser_url = f"http://{HOST}:{APP_PORT}/"
        data_dir = default_data_dir()
        store = Store(data_dir / "local-ai.sqlite3")
        catalog = ModelCatalog(data_dir / SETTINGS_FILE, default_runtime_dir())
        api_key = new_api_key()      # this launch only; held in memory, never shown or saved
        runner = ModelRunner(executable, catalog, model_url, api_key)
        with make_server(store, LocalModel(model_url, api_key=api_key), APP_PORT, catalog, runner) as app:
            tried: set[str] = set()
            standard_only = ""
            while True:
                name, model_path = choose_model(catalog, tried)
                ctx_size = CONTEXT_SIZES[0] if name == standard_only else catalog.context_choice()
                print(f"Starting {model_path.name}. Keep this window open while you use Jason Local AI. "
                      "The first start after switching the computer on can take a few minutes.", flush=True)
                catalog.update(launched_model=name, last_launch={"model": name, "status": "starting", "at": stamp()})
                try:
                    runner.start(name, model_path, ctx_size)
                except RuntimeError as exc:
                    catalog.update(last_launch={"model": name, "status": "failed", "at": stamp(), "message": str(exc)})
                    print(f"{model_path.name} did not start: {exc}", flush=True)
                    if ctx_size != CONTEXT_SIZES[0]:
                        # A larger working memory may not fit this GPU. Go back to the standard size first.
                        standard_only = name
                        print(f"Trying {model_path.name} again with the standard working memory "
                              f"({CONTEXT_SIZES[0]:,} tokens).", flush=True)
                        continue
                    if os.getenv("LAI_MODEL_FILE", "").strip():
                        raise
                    tried.add(name)
                    offer_fallback(catalog, name, tried)
                    continue
                if name == standard_only:
                    catalog.set_context(CONTEXT_SIZES[0])
                catalog.mark_working(name)
                catalog.update(last_launch={"model": name, "status": "ready", "at": stamp()})
                print(f"Jason Local AI is ready at {browser_url} using {model_path.name}", flush=True)
                webbrowser.open(browser_url)
                serve(app)
                return 0
    except KeyboardInterrupt:
        print("\nJason Local AI stopped.")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Jason Local AI could not start: {exc}", file=sys.stderr)
        return 1
    finally:
        if runner is not None:
            runner.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
