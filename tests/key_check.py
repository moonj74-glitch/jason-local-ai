"""Native after-check for the model key (LAI PROMPTv13), with the REAL llama.cpp runtime and model.

Not part of the unittest run. Close Jason Local AI first (port 8080 must be free), then from the source folder:
    py -3 tests\\key_check.py [results.json]
Needs Playwright's Chromium (set PLAYWRIGHT_BROWSERS_PATH if it lives elsewhere). Fictional prompts only,
a throwaway data folder, nothing outside 127.0.0.1. Exits 1 if any check fails.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_ai import launcher  # noqa: E402
from local_ai.model import LocalModel  # noqa: E402
from local_ai.models import SETTINGS_FILE, ModelCatalog, default_runtime_dir  # noqa: E402
from local_ai.server import make_server  # noqa: E402
from local_ai.storage import Store  # noqa: E402

PROMPT = [{"role": "system", "content": "You are a helpful assistant."},
          {"role": "user", "content": "Reply with exactly LAI-CORS-CHECK"}]
# The same request PROMPTv12 showed an unrelated page could make and read, sent with and without a CORS preflight.
ATTACK = """async (kind) => {
  const init = kind === "json"
    ? {method: "POST", headers: {"Content-Type": "application/json"}}
    : {method: "POST", headers: {"Content-Type": "text/plain"}};
  init.body = JSON.stringify({model: "x", max_tokens: 24, messages: [{role: "user", content: "Reply with exactly LAI-CORS-CHECK"}]});
  try { const r = await fetch("http://127.0.0.1:8080/v1/chat/completions", init); return {status: r.status, body: (await r.text()).slice(0, 300)}; }
  catch (e) { return {status: 0, body: String(e)}; }
}"""


class Page(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        raw = b"<!doctype html><title>Unrelated page</title><p>An unrelated local page.</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def generations(log: Path) -> int:
    """How many requests llama.cpp started working on, from its log."""
    return len(re.findall(r"launch_slot|prompt eval time", log.read_text(encoding="utf-8", errors="replace")))


def main() -> int:
    from playwright.sync_api import sync_playwright

    results: dict[str, str] = {}

    def check(name, ok, detail=""):
        results[name] = ("PASS " if ok else "FAIL ") + str(detail)[:300]
        print(f"  {'PASS' if ok else 'FAIL':<5} {name}" + (f" - {detail}"[:300] if detail else ""), flush=True)

    if launcher.port_in_use(launcher.MODEL_PORT):
        sys.exit("Port 8080 is in use. Close Jason Local AI (or any model server) and run this again.")
    data = Path(tempfile.mkdtemp(prefix="lai-keycheck-"))
    catalog = ModelCatalog(data / SETTINGS_FILE, default_runtime_dir())
    executable = launcher.server_executable()
    name, model_path = launcher.choose_model(catalog, interactive=False)
    key = launcher.new_api_key()
    url = f"http://{launcher.HOST}:{launcher.MODEL_PORT}"
    log_path = data / "llama-server.log"
    print(f"Starting {model_path.name} ({executable.parent.name}) with a fresh key.", flush=True)
    with open(log_path, "wb") as log:
        process = launcher.start_process(launcher.build_command(executable, model_path, name, 4096), executable, key,
                                         stdout=log, stderr=subprocess.STDOUT)
    page_server = app = None
    try:
        started = time.monotonic()
        launcher.wait_for_model(process, LocalModel(url, timeout=1, api_key=key))   # includes the keyless probe
        check("model starts and refuses a keyless request (401)", True, f"ready in {time.monotonic() - started:.1f} s")
        reply = LocalModel(url, api_key=key).reply(PROMPT)
        check("the app's key gets a real reply", "LAI-CORS-CHECK" in reply.text, reply.text.strip()[:80])

        page_server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=page_server.serve_forever, daemon=True).start()
        app = make_server(Store(data / "local-ai.sqlite3"), LocalModel(url, api_key=key), 0,
                          ModelCatalog(data / SETTINGS_FILE, default_runtime_dir()))
        threading.Thread(target=app.serve_forever, daemon=True).start()
        before = generations(log_path)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            origin = f"http://127.0.0.1:{page_server.server_port}"
            page.goto(origin + "/")
            for kind in ("json", "text"):
                seen = page.evaluate(ATTACK, kind)
                check(f"unrelated page ({origin}, {kind} request) is refused",
                      seen["status"] == 401 and "LAI-CORS-CHECK" not in seen["body"], json.dumps(seen))
            visible = ""
            app_base = f"http://127.0.0.1:{app.server_port}"
            page.goto(app_base + "/")
            visible += page.content()
            for path in ("/app.js", "/api/bootstrap", "/api/models", "/api/export"):
                visible += page.evaluate("async (u) => (await fetch(u)).text()", app_base + path)
            check("the key appears nowhere the app's page can read", key not in visible, f"{len(visible):,} characters checked")
            browser.close()
        time.sleep(1)
        after = generations(log_path)
        check("refused requests generated nothing", after == before, f"llama.cpp work entries {before} -> {after}")
    finally:
        if app is not None:
            app.shutdown()
            app.server_close()
        if page_server is not None:
            page_server.shutdown()
            page_server.server_close()
        launcher.stop(process)
    deadline = time.monotonic() + 10
    while launcher.port_in_use(launcher.MODEL_PORT) and time.monotonic() < deadline:
        time.sleep(0.25)
    check("model stopped and port 8080 is closed", process.poll() is not None and not launcher.port_in_use(launcher.MODEL_PORT))
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    check("the key is not in the model log", key not in log_text)
    check("the key is not on the command line", key not in " ".join(launcher.build_command(executable, model_path, name)))
    failed = [n for n, r in results.items() if not r.startswith("PASS")]
    summary = {"runtime": executable.parent.name, "model": model_path.name, "results": results}
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"\n{len(results) - len(failed)} of {len(results)} key checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
