"""Start the chosen local model in llama.cpp. Used by the double-click start-model.cmd.

It reads the model chosen in the app (Model setting), checks the file, and starts
llama-server on 127.0.0.1:8080 only. If the chosen model is missing or fails to
load, it offers the last model that worked.
"""

import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

from .models import SETTINGS_FILE, ModelCatalog
from .server import default_data_dir


HOST = "127.0.0.1"
PORT = 8080
READY_TIMEOUT_SECONDS = 600


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip().strip('"')
    except EOFError:
        return ""


def port_in_use(port: int | None = None) -> bool:
    port = port or PORT
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((HOST, port)) == 0


def build_command(server: str, model_path: Path, alias: str, settings: dict) -> list[str]:
    ctx = str(settings.get("ctx_size") or 4096)
    layers = str(settings.get("gpu_layers") if settings.get("gpu_layers") is not None else 99)
    return [server, "--model", str(model_path), "--alias", alias,
            "--host", HOST, "--port", str(PORT), "--ctx-size", ctx, "--gpu-layers", layers]


def wait_until_ready(process, port: int | None = None, timeout: float | None = None, poll: float = 1.0) -> bool:
    """True once llama-server answers /health with 200; False if it exits first or times out."""
    port = port or PORT
    timeout = timeout or READY_TIMEOUT_SECONDS
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            with opener.open(f"http://{HOST}:{port}/health", timeout=2) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(poll)
    return False


def server_path(catalog: ModelCatalog) -> str:
    settings = catalog.load()
    path = os.getenv("LAI_LLAMA_SERVER", "").strip() or settings.get("server_path", "")
    while not path or not Path(path).is_file():
        if path:
            print(f"Could not find llama-server.exe at {path}")
        path = _ask("Full path to llama-server.exe (or press Enter to quit): ")
        if not path:
            raise SystemExit(1)
    if not os.getenv("LAI_LLAMA_SERVER") and settings.get("server_path") != path:
        catalog.update(server_path=path)
    return path


def ask_for_model_file(catalog: ModelCatalog) -> str:
    while True:
        path = _ask("Full path to a .gguf model file (or press Enter to quit): ")
        if not path:
            raise SystemExit(1)
        file = Path(path)
        if file.is_file() and file.suffix.lower() == ".gguf":
            catalog.update(model_dir=str(file.parent), next_model=file.name)
            return file.name
        print(f"No .gguf file was found at {path}")


def choose_model(catalog: ModelCatalog) -> tuple[str, Path, str]:
    """Returns (name for the app, full path, alias). Offers the last working model on problems."""
    override = os.getenv("LAI_MODEL_PATH", "").strip()
    if override:
        print(f"LAI_MODEL_PATH is set, so the app's Model choice is ignored this time: {override}")
        return Path(override).name, Path(override), Path(override).name
    settings = catalog.load()
    name = settings.get("next_model") or ""
    if not name or not catalog.model_dir(settings):
        print("No model has been chosen yet.")
        name = ask_for_model_file(catalog)
    while True:
        entry = catalog.describe_file(name)
        if not entry["problem"]:
            if entry["warning"]:
                print(f"Note: {entry['label']} {entry['warning']}")
            return name, catalog.resolve(name), name
        print(f"\nCan't start {entry['label'] or name}: it {entry['problem']}")
        name = offer_last_working(catalog, name)


def offer_last_working(catalog: ModelCatalog, failed: str) -> str:
    last = catalog.revert_target(exclude=failed)
    if last:
        answer = _ask(f"Press Enter to start the last working model, {Path(last).name}, instead, "
                      "or type Q to quit: ")
        if answer.lower() == "q":
            raise SystemExit(1)
        catalog.update(next_model=last)
        print(f"Switched back. {Path(last).name} is now the chosen model.")
        return last
    print("There is no other working model to switch back to.")
    return ask_for_model_file(catalog)


def run(popen=subprocess.Popen) -> int:
    catalog = ModelCatalog(default_data_dir() / SETTINGS_FILE)
    print("Jason Local AI - model launcher")
    print(f"Model settings: {catalog.path}\n")
    if port_in_use():
        print(f"A model server is already running at {HOST}:{PORT}.")
        print("To switch models, close that model window first, then double-click start-model.cmd again.")
        return 1
    server = server_path(catalog)
    while True:
        name, model_path, alias = choose_model(catalog)
        print(f"\nStarting {Path(name).name} on this computer only ({HOST}:{PORT}).")
        print("Loading can take a minute. Keep this window open while you use the app.\n")
        catalog.update(launched_model=name, last_launch={"model": name, "status": "starting", "at": time.strftime("%Y-%m-%d %H:%M")})
        process = popen(build_command(server, model_path, alias, catalog.load()))
        try:
            if wait_until_ready(process):
                catalog.mark_working(name)
                catalog.update(last_launch={"model": name, "status": "ready", "at": time.strftime("%Y-%m-%d %H:%M")})
                print(f"\nReady: {Path(name).name}. Open or refresh Jason Local AI to use it.\n")
                return process.wait()
        except KeyboardInterrupt:
            process.terminate()
            return 0
        if process.poll() is None:
            process.terminate()
        catalog.update(last_launch={"model": name, "status": "failed", "at": time.strftime("%Y-%m-%d %H:%M")})
        print(f"\n{Path(name).name} did not start. The messages above show what llama.cpp reported.")
        print("Common causes: a llama.cpp build too old for this model, a damaged download, or not enough GPU memory.")
        if os.getenv("LAI_MODEL_PATH"):
            return 1
        offer_last_working(catalog, name)


def main():
    sys.exit(run())


if __name__ == "__main__":
    main()
