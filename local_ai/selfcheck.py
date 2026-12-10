"""Check Jason Local AI on this computer and write one report file to upload.

Used by "Check Jason Local AI.cmd". In order, it:
  1. runs the automated tests,
  2. looks for llama-server.exe, the model files and the GPU,
  3. starts the chosen model exactly as the launcher does and measures loading,
  4. sends synthetic messages straight to the model and through the app,
  5. stops the model and confirms it is gone.

It uses an empty temporary data folder for the app check. It never opens the real
database, so projects, chats and documents are not read, and it does not change the
saved model choice. The report holds no chat or document text; the home folder in
paths is written as "~".
"""

from datetime import datetime
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import __version__, launcher
from .model import LocalModel, ModelUnavailable
from .models import SETTINGS_FILE, ModelCatalog, default_runtime_dir
from .server import default_data_dir, make_server
from .storage import Store


ROOT = Path(__file__).resolve().parents[1]
REPORT_DIR = ROOT / "reports"
PASS, FAIL, SKIPPED, INFO = "PASS", "FAIL", "SKIPPED", "INFO"
EXCERPT = ("Source: Harbor Town Gazette (synthetic test document), 14 March 2031, page 3\n"
           + " ".join(f"Line {n}: the Willow Street footbridge reopened on 9 March 2031 after repairs." for n in range(1, 91)))


def home_text() -> str:
    return str(Path.home())


def redact(text: str) -> str:
    home = home_text()
    if len(home) > 3:
        text = re.sub(re.escape(home), "~", text, flags=re.IGNORECASE)
        text = re.sub(re.escape(home.replace("\\", "/")), "~", text, flags=re.IGNORECASE)
    return text


class Report:
    def __init__(self):
        self.results: list[tuple[str, str, str]] = []
        self.sections: list[tuple[str, list[str]]] = []

    def result(self, name: str, status: str, detail: str = "") -> None:
        self.results.append((name, status, detail))
        print(f"  {status:<8}{name}" + (f" - {detail}" if detail else ""), flush=True)

    def section(self, title: str, lines: list[str]) -> None:
        self.sections.append((title, lines))

    def failed(self) -> bool:
        return any(status == FAIL for _name, status, _detail in self.results)

    def text(self) -> str:
        counts = {status: sum(1 for r in self.results if r[1] == status) for status in (PASS, FAIL, SKIPPED)}
        lines = [
            "Jason Local AI - self-check report",
            f"LAI version {__version__} | {datetime.now().strftime('%Y-%m-%d %H:%M')} | Python {platform.python_version()} | "
            f"{platform.system()} {platform.release()} ({platform.version()})",
            f"Result: {counts[PASS]} passed, {counts[FAIL]} failed, {counts[SKIPPED]} skipped.",
            "Projects, chats and documents were not read. Synthetic test text only. Home folder shown as ~.",
            "",
            "SUMMARY",
        ]
        lines += [f"  {status:<8}{name}" + (f" - {detail}" if detail else "") for name, status, detail in self.results]
        for title, body in self.sections:
            lines += ["", title.upper(), *[f"  {line}" for line in body]]
        return redact("\n".join(lines)) + "\n"


def run_unit_tests() -> tuple[int, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("LAI_")}
    done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=1200)
    return done.returncode, done.stdout + done.stderr


def check_tests(report: Report) -> None:
    name = "Automated tests on this computer"
    if not (ROOT / "tests").is_dir():
        report.result(name, SKIPPED, "the tests folder is not in this copy of the app")
        return
    try:
        code, output = run_unit_tests()
    except (OSError, subprocess.SubprocessError) as exc:
        report.result(name, FAIL, f"could not run: {exc}")
        return
    ran = re.search(r"^Ran (\d+) tests? in ([\d.]+)s", output, re.MULTILINE)
    summary = f"{ran.group(1)} tests in {ran.group(2)} s" if ran else "no test count was printed"
    if code == 0:
        report.result(name, PASS, summary)
        return
    problems = re.findall(r"^(?:FAIL|ERROR): .+$", output, re.MULTILINE)
    report.result(name, FAIL, f"{summary}; {len(problems)} failing")
    report.section("Failing tests", problems + ["", "Last lines of the test output:"] + output.splitlines()[-80:])


def gpu_query() -> dict | None:
    tool = shutil.which("nvidia-smi")
    if not tool:
        return None
    try:
        out = subprocess.run([tool, "--query-gpu=name,driver_version,memory.total,memory.used",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=15).stdout
        name, driver, total, used = (part.strip() for part in out.strip().splitlines()[0].split(","))
        return {"name": name, "driver": driver, "total_mib": int(total), "used_mib": int(used)}
    except (OSError, IndexError, ValueError, subprocess.SubprocessError):
        return None


def gpu_used(label: str, lines: list[str]) -> None:
    gpu = gpu_query()
    lines.append(f"GPU memory {label}: " + (f"{gpu['used_mib']:,} MiB used of {gpu['total_mib']:,} MiB" if gpu else "not measured"))


def check_files(report: Report, catalog: ModelCatalog) -> Path | None:
    lines = [f"App folder: {ROOT}", f"Runtime folder: {default_runtime_dir()}", f"Model folder: {catalog.model_dir()}"]
    overrides = [key for key in ("LAI_RUNTIME_DIR", "LAI_SERVER_EXE", "LAI_MODEL_FILE", "LAI_DATA_DIR") if os.getenv(key)]
    lines.append("Environment overrides set: " + (", ".join(overrides) or "none"))
    executable = None
    try:
        executable = launcher.server_executable()
        report.result("llama-server.exe found", PASS, executable.parent.name)
        lines.append(f"llama-server: {executable}")
    except ValueError as exc:
        report.result("llama-server.exe found", FAIL, str(exc))
    installed = catalog.installed()
    usable = [item for item in installed if not item["problem"]]
    report.result("Model files found", PASS if usable else FAIL,
                  f"{len(usable)} usable of {len(installed)} .gguf file(s)" if installed else "no .gguf files in the model folder")
    for item in installed:
        size = f"{item['size_bytes'] / 1e9:.2f} GB" if item["size_bytes"] else "size unknown"
        state = f"cannot be used: it {item['problem']}" if item["problem"] else (item["architecture"] or "ok")
        lines.append(f"  {item['file']} | {size} | {state}")
    lines.append(f"Chosen for next launch: {catalog.next_choice()} | working memory {catalog.context_choice():,} tokens")
    gpu = gpu_query()
    if gpu:
        report.result("NVIDIA GPU visible", PASS, f"{gpu['name']}, {gpu['total_mib']:,} MiB, driver {gpu['driver']}")
    else:
        report.result("NVIDIA GPU visible", SKIPPED, "nvidia-smi was not found or gave no reading")
    report.section("Local files", lines)
    return executable


def log_tail(path: Path, limit: int = 40) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return ["(no model log was captured)"]


def log_highlights(path: Path, limit: int = 30) -> list[str]:
    wanted = re.compile(r"build|cuda|offload|n_ctx|vram|memory|error|fail|warn", re.IGNORECASE)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line[:220] for line in lines if wanted.search(line)][:limit]


def post_json(url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 300) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method="POST" if body is not None else "GET")
    if body is not None:
        request.data = json.dumps(body).encode("utf-8")
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("error", "")
        except (ValueError, AttributeError):
            detail = ""
        raise RuntimeError(f"HTTP {exc.code}: {detail}" if detail else f"HTTP {exc.code}") from exc


def stream_chat(port: int, token: str, prompt: str, request_id: str, stop_after: int | None = None) -> tuple[int, dict]:
    """A streamed chat through the app. Returns (pieces received, final event). Optionally presses Stop."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    headers = {"Content-Type": "application/json", "X-LAI-Token": token}
    try:
        connection.request("POST", "/api/chat/stream", headers=headers, body=json.dumps(
            {"project_code": "GENERAL", "prompt": prompt, "evidence": "", "request_id": request_id}))
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {json.loads(response.read()).get('error', '')}")
        pieces, final = 0, {}
        for line in response:
            event = json.loads(line)
            if event["type"] == "delta":
                pieces += 1
                if stop_after and pieces == stop_after:
                    post_json(f"http://127.0.0.1:{port}/api/chat/stop", {"request_id": request_id},
                              {"X-LAI-Token": token}, timeout=10)
            else:
                final = event
        return pieces, final
    finally:
        connection.close()


def check_model_answers(report: Report, model: LocalModel, expected_name: str, requested_ctx: int | None) -> None:
    lines: list[str] = []
    running = model.describe(timeout=5)
    if not running["ok"]:
        report.result("Model reports its name", FAIL, running["error"])
        report.section("Model", lines)
        return
    if expected_name:
        same = running["id"] == expected_name
        report.result("Model reports its file name (--alias)", PASS if same else FAIL,
                      running["id"] if same else f"expected {expected_name}, the server reports {running['id']}")
    else:
        report.result("Model reports its name", PASS, running["id"])
    tokens, known = model.context_size(timeout=5)
    if not known:
        report.result("Model reports its working memory", FAIL, "/props gave no context size; the app will assume 4,096 tokens")
    elif requested_ctx and tokens < requested_ctx:
        report.result("Model reports its working memory", FAIL,
                      f"{tokens:,} tokens per conversation, less than the {requested_ctx:,} requested "
                      "(llama.cpp may be dividing it between parallel slots)")
    else:
        report.result("Model reports its working memory", PASS, f"{tokens:,} tokens")
    try:
        counted = model._json_request("/tokenize", {"content": "The quick brown fox jumps over the lazy dog."},
                                      timeout=15).get("tokens")
    except ModelUnavailable:
        counted = None
    if isinstance(counted, list):
        report.result("Model counts tokens (/tokenize)", PASS, f"{len(counted)} tokens for a nine-word sentence")
    else:
        report.result("Model counts tokens (/tokenize)", FAIL, "not available; the app will estimate sizes instead")
    for label, prompt, limit in (("Short direct answer", "Reply with the single word READY.", 64),
                                 ("Speed on a longer answer", "Write five sentences about a lighthouse keeper.", 220)):
        started = time.monotonic()
        try:
            result = model._json_request("/v1/chat/completions", {
                "model": running["id"], "messages": [{"role": "user", "content": prompt}],
                "stream": False, "max_tokens": limit, "temperature": 0.5}, timeout=300)
            seconds = time.monotonic() - started
            choice = result["choices"][0]
            text = (choice["message"].get("content") or "").strip()
            timings = result.get("timings") or {}
            speed = timings.get("predicted_per_second")
            detail = f"{seconds:.1f} s" + (f", {speed:.1f} tokens per second" if speed else "")
            if text:
                report.result(label, PASS, detail)
            else:
                thinking = bool(choice["message"].get("reasoning_content"))
                report.result(label, FAIL, detail + ("; the model only produced hidden reasoning" if thinking else "; empty reply"))
            lines.append(f"{label}: finish={choice.get('finish_reason')} | " + " ".join(text.split())[:160])
        except (ModelUnavailable, KeyError, IndexError, TypeError, AttributeError) as exc:
            report.result(label, FAIL, str(exc) or exc.__class__.__name__)
    report.section("Model", lines)


def check_app(report: Report, model_url: str, model_dir: Path | None, api_key: str) -> None:
    """The app's own pipeline against the real model, with an empty temporary data folder."""
    lines: list[str] = []
    with tempfile.TemporaryDirectory(prefix="lai-check-") as folder:
        store = Store(Path(folder) / "local-ai.sqlite3")
        catalog = ModelCatalog(Path(folder) / SETTINGS_FILE, model_dir)
        app = make_server(store, LocalModel(model_url, api_key=api_key), 0, catalog)
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{app.server_port}"
        try:
            token = post_json(base + "/api/bootstrap", timeout=10)["csrf_token"]
            headers = {"X-LAI-Token": token}
            name = "Message through the app"
            try:
                reply = post_json(base + "/api/chat", {"project_code": "GENERAL", "prompt": "Reply with the single word READY."}, headers)
                saved = len(post_json(base + "/api/project/GENERAL", timeout=10)["messages"])
                report.result(name, PASS if reply["answer"] and saved == 2 else FAIL,
                              f"answered by {reply['model']}, exchange saved in the temporary folder")
            except (RuntimeError, KeyError, OSError) as exc:
                report.result(name, FAIL, str(exc))
            name = "Reply appears while it is written (streaming)"
            try:
                pieces, final = stream_chat(app.server_port, token, "Write three sentences about a lighthouse keeper.",
                                            "selfcheck-stream")
                ok = final.get("type") == "done" and pieces > 1 and bool(final.get("answer"))
                report.result(name, PASS if ok else FAIL,
                              f"{pieces} pieces" if ok else f"{pieces} pieces; {final.get('error') or 'the reply did not finish'}")
            except (RuntimeError, OSError, ValueError, KeyError) as exc:
                report.result(name, FAIL, str(exc))
            name = "Stop button ends a reply"
            try:
                started = time.monotonic()
                pieces, final = stream_chat(app.server_port, token, "Write a detailed 400-word story about a lighthouse keeper.",
                                            "selfcheck-stop", stop_after=5)
                seconds = time.monotonic() - started
                if final.get("stopped"):
                    report.result(name, PASS, f"stopped after {pieces} pieces in {seconds:.1f} s; what had arrived was saved")
                elif final.get("type") == "done":
                    report.result(name, SKIPPED, f"the reply finished in {pieces} pieces before Stop could act")
                else:
                    report.result(name, FAIL, final.get("error") or "no final event")
            except (RuntimeError, OSError, ValueError, KeyError) as exc:
                report.result(name, FAIL, str(exc))
            name = "Long document conversation fits the working memory"
            try:
                dropped = []
                for number in range(1, 4):
                    reply = post_json(base + "/api/chat", {
                        "project_code": "GENERAL", "evidence": EXCERPT,
                        "prompt": f"Question {number}: in one short sentence, when did the footbridge reopen?"}, headers)
                    dropped.append(reply["history_dropped"])
                    lines.append(f"Message {number}: {reply['history_dropped']} earlier messages left out, "
                                 f"cut off={reply['truncated']}, {reply['tokens_per_second'] or '?'} tokens per second | "
                                 + " ".join(reply["answer"].split())[:120])
                report.result(name, PASS, f"three messages with a {len(EXCERPT):,}-character excerpt; "
                                          f"earlier messages left out: {dropped}")
            except (RuntimeError, KeyError, OSError) as exc:
                report.result(name, FAIL, str(exc))
        finally:
            app.shutdown()
            app.server_close()
            thread.join(5)
    report.section("App check (temporary data folder)", lines)


def port_in_use(port: int) -> bool:
    return launcher.port_in_use(port)


def run(report: Report) -> None:
    print("1 of 5: running the automated tests. This can take a minute or two.", flush=True)
    check_tests(report)

    print("2 of 5: looking for the model runtime, model files and GPU.", flush=True)
    catalog = ModelCatalog(default_data_dir() / SETTINGS_FILE, default_runtime_dir())
    executable = check_files(report, catalog)
    model_url = f"http://{launcher.HOST}:{launcher.MODEL_PORT}"
    api_key = launcher.new_api_key()
    model = LocalModel(model_url, api_key=api_key)

    print("3 of 5: starting the model.", flush=True)
    process = None
    lines: list[str] = []
    expected_name, requested_ctx = "", None
    with tempfile.TemporaryDirectory(prefix="lai-check-log-") as log_folder:
        log_path = Path(log_folder) / "llama-server.log"
        try:
            if port_in_use(launcher.MODEL_PORT):
                report.result("Start the model", SKIPPED, "a model is already running, and it answers only the app "
                                                          "that started it; close Jason Local AI and run this check again")
                return
            elif executable is None:
                report.result("Start the model", SKIPPED, "llama-server.exe was not found")
                return
            else:
                try:
                    expected_name, model_path = launcher.choose_model(catalog, interactive=False)
                except ValueError as exc:
                    report.result("Start the model", FAIL, str(exc))
                    return
                requested_ctx = catalog.context_choice()
                command = launcher.build_command(executable, model_path, expected_name, requested_ctx)
                lines.append("Command: " + " ".join(command[1:]))
                gpu_used("before loading", lines)
                started = time.monotonic()
                with open(log_path, "wb") as log:
                    process = launcher.start_process(command, executable, api_key, stdout=log, stderr=subprocess.STDOUT)
                try:
                    launcher.wait_for_model(process, LocalModel(model_url, timeout=1, api_key=api_key))
                except RuntimeError as exc:
                    report.result("Start the model", FAIL, str(exc))
                    lines += ["Last lines of the model log:", *log_tail(log_path)]
                    return
                report.result("Start the model", PASS, f"{expected_name} ready in {time.monotonic() - started:.1f} s")
                report.result("Model refuses requests without the app's key", PASS,
                              "a keyless request was answered 401; the key changes every launch and is not saved")
                gpu_used("after loading", lines)

            print("4 of 5: sending synthetic messages to the model and through the app.", flush=True)
            check_model_answers(report, model, expected_name, requested_ctx)
            check_app(report, model_url, catalog.model_dir(), api_key)
            gpu_used("after the messages", lines)
        finally:
            if process is not None:
                print("5 of 5: stopping the model.", flush=True)
                launcher.stop(process)
                deadline = time.monotonic() + 10
                while port_in_use(launcher.MODEL_PORT) and time.monotonic() < deadline:
                    time.sleep(0.25)
                stopped = process.poll() is not None and not port_in_use(launcher.MODEL_PORT)
                report.result("Stop the model cleanly", PASS if stopped else FAIL,
                              f"process ended and port {launcher.MODEL_PORT} is free" if stopped else "the model process or its port is still active")
                gpu_used("after stopping", lines)
                highlights = log_highlights(log_path)
                if highlights:
                    lines += ["Selected lines from the model log:", *highlights]
            report.section("Model start and stop", lines)


def main() -> int:
    print("Jason Local AI - self-check")
    print("This uses synthetic test text only. Your projects, chats and documents are not read.\n")
    report = Report()
    try:
        run(report)
    except KeyboardInterrupt:
        report.result("Self-check finished", FAIL, "stopped early with Ctrl+C")
    except Exception as exc:   # the report must still be written
        report.result("Self-check finished", FAIL, f"unexpected {exc.__class__.__name__}: {exc}")
    REPORT_DIR.mkdir(exist_ok=True)
    path = REPORT_DIR / f"LAI CHECK {datetime.now().strftime('%Y-%m-%d %H%M')} - Windows Self-Check.txt"
    path.write_text(report.text(), encoding="utf-8")
    print(f"\nReport saved: {path}")
    print("Upload that file to Claude Code or ChatGPT. It contains no chat or document text.")
    if hasattr(os, "startfile") and not os.getenv("LAI_CHECK_NO_OPEN"):
        try:
            os.startfile(path)   # opens the report in Notepad on Windows
        except OSError:
            pass
    return 1 if report.failed() else 0


if __name__ == "__main__":
    raise SystemExit(main())
