"""Start the installed Windows model runtime and the app from one launcher.

Used by "Start Jason Local AI.cmd". Starts the chosen model (the app's Model
setting), waits for it to report ready, serves the app on 127.0.0.1:8765, opens
the browser and stops the model when the app stops. If the chosen model is
missing, unusable or fails to load, it offers the most recent other model that
worked.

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
import socket
import subprocess
import sys
import time
import webbrowser

from .model import LocalModel, ModelUnavailable
from .models import CONTEXT_SIZES, SETTINGS_FILE, ModelCatalog, default_runtime_dir
from .server import default_data_dir, make_server
from .storage import Store


HOST = "127.0.0.1"
MODEL_PORT = 8080
APP_PORT = 8765
READY_SECONDS = 90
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


def wait_for_model(process: subprocess.Popen, model: LocalModel) -> None:
    # LocalModel refuses redirects and proxies, so a redirecting /health never counts as ready.
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"llama.cpp exited with code {process.returncode}. Check the model log above.")
        try:
            if model.is_ready() and process.poll() is None:
                return
        except ModelUnavailable:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"llama.cpp did not report ready within {READY_SECONDS} seconds. Check the model log above.")


def stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=STOP_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def offer_fallback(catalog: ModelCatalog, failed: str, tried: set[str]) -> str:
    """Offer the most recent other working model; returns its name or raises RuntimeError."""
    data = catalog.load()
    target = next((name for name in catalog.working_history(data)
                   if name != failed and name not in tried and not catalog.describe_file(name, data)["problem"]), "")
    if not target:
        raise RuntimeError("No other model that has worked before is available. "
                           "Choose a model in the app, or set LAI_MODEL_FILE, and start again.")
    answer = _ask(f"Press Enter to start the last working model, {Path(target).name}, instead, or type Q to quit: ")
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
    try:
        if port_in_use(MODEL_PORT):
            raise RuntimeError(f"Port {MODEL_PORT} is already in use. Close the previous model-server window and try again.")
        executable = server_executable()
        model_url = f"http://{HOST}:{MODEL_PORT}"
        browser_url = f"http://{HOST}:{APP_PORT}/"
        data_dir = default_data_dir()
        store = Store(data_dir / "local-ai.sqlite3")
        catalog = ModelCatalog(data_dir / SETTINGS_FILE, default_runtime_dir())
        with make_server(store, LocalModel(model_url), APP_PORT, catalog) as app:
            tried: set[str] = set()
            while True:
                name, model_path = choose_model(catalog, tried)
                ctx_size = catalog.context_choice()
                print(f"Starting {model_path.name}. Keep this window open while you use Jason Local AI.", flush=True)
                catalog.update(launched_model=name, last_launch={"model": name, "status": "starting", "at": stamp()})
                process = subprocess.Popen(build_command(executable, model_path, name, ctx_size), cwd=executable.parent)
                try:
                    try:
                        wait_for_model(process, LocalModel(model_url, timeout=1))
                    except RuntimeError as exc:
                        stop(process)
                        catalog.update(last_launch={"model": name, "status": "failed", "at": stamp(), "message": str(exc)})
                        print(f"{model_path.name} did not start: {exc}", flush=True)
                        if ctx_size != CONTEXT_SIZES[0]:
                            # A larger working memory may not fit this GPU. Go back to the standard size first.
                            catalog.set_context(CONTEXT_SIZES[0])
                            print(f"Trying {model_path.name} again with the standard working memory "
                                  f"({CONTEXT_SIZES[0]:,} tokens).", flush=True)
                            continue
                        if os.getenv("LAI_MODEL_FILE", "").strip():
                            raise
                        tried.add(name)
                        offer_fallback(catalog, name, tried)
                        continue
                    catalog.mark_working(name)
                    catalog.update(last_launch={"model": name, "status": "ready", "at": stamp()})
                    print(f"Jason Local AI is ready at {browser_url} using {model_path.name}", flush=True)
                    webbrowser.open(browser_url)
                    serve(app)
                    return 0
                finally:
                    stop(process)
    except KeyboardInterrupt:
        print("\nJason Local AI stopped.")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Jason Local AI could not start: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
