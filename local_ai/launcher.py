"""Start the installed Windows model runtime and the app from one launcher."""

import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import webbrowser

from .model import LocalModel, ModelUnavailable
from .server import default_data_dir, make_server
from .storage import Store


def model_files() -> tuple[Path, Path]:
    folder = Path(os.getenv("LAI_RUNTIME_DIR") or (Path.home() / "Desktop" / "LOCAL AI"))
    server_override = os.getenv("LAI_SERVER_EXE")
    if server_override:
        executable = Path(server_override).expanduser().resolve()
    else:
        candidates = list(folder.glob("llama-*-bin-win-cuda-*-x64/llama-server.exe"))
        if len(candidates) != 1:
            raise ValueError(f"Expected one extracted CUDA llama.cpp folder in {folder}. "
                             "Set LAI_SERVER_EXE to choose the exact executable.")
        executable = candidates[0].resolve()
    model = Path(os.getenv("LAI_MODEL_FILE") or (folder / "Qwen3.5-4B-Q4_K_M.gguf")).expanduser().resolve()
    for path in (executable, model):
        if not path.is_file():
            raise ValueError(f"Required local file missing: {path}")
    return executable, model


def wait_for_model(process: subprocess.Popen, model: LocalModel) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"llama.cpp exited with code {process.returncode}. Check the model log above.")
        try:
            if model.is_ready() and process.poll() is None:
                return
        except ModelUnavailable:
            pass
        time.sleep(0.25)
    raise RuntimeError("llama.cpp did not report ready within 90 seconds. Check the model log above.")


def main() -> int:
    try:
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", 8080)) == 0:
                raise RuntimeError("Port 8080 is already in use. Close the previous model-server window and try again.")
        executable, model_path = model_files()
        model_url = "http://127.0.0.1:8080"
        browser_url = "http://127.0.0.1:8765/"
        store = Store(default_data_dir() / "local-ai.sqlite3")
        with make_server(store, LocalModel(model_url), 8765) as app:
            print("Starting the local model. Keep this window open while you use Jason Local AI.", flush=True)
            process = subprocess.Popen([
                str(executable), "--model", str(model_path), "--host", "127.0.0.1",
                "--port", "8080", "--ctx-size", "4096", "--device", "CUDA0",
                "--gpu-layers", "99", "--reasoning", "off",
            ], cwd=executable.parent)
            try:
                wait_for_model(process, LocalModel(model_url, timeout=1))
                print(f"Jason Local AI is ready at {browser_url}", flush=True)
                webbrowser.open(browser_url)
                app.serve_forever()
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait()
    except KeyboardInterrupt:
        print("\nJason Local AI stopped.")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Jason Local AI could not start: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
