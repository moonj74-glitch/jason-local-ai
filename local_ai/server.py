"""Single-user, loopback-only API and static interface. No external dependencies."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import re
import secrets
import sys
import threading
from urllib.parse import urlsplit

from . import __version__
from .documents import MAX_FILE_BYTES, MAX_SOURCE_REQUEST_BYTES, read_source
from .model import HISTORY_MESSAGES, LocalModel, ModelUnavailable, StreamControl, build_context
from .models import SETTINGS_FILE, ModelCatalog, default_runtime_dir
from .storage import Store


WEB_DIR = Path(__file__).with_name("web")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def default_data_dir() -> Path:
    explicit = os.getenv("LAI_DATA_DIR")
    if explicit:
        return Path(explicit).expanduser().resolve()
    if sys.platform == "win32":
        return Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "JasonLocalAI"
    return Path.home() / ".local" / "share" / "jason-local-ai"


REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def model_status(catalog: ModelCatalog, model: LocalModel, runner=None) -> dict:
    running = model.describe()
    if running["ok"]:
        tokens, known = model.context_size()
        running["context_tokens"] = tokens if known else None
    status = catalog.status(running, os.getenv("LAI_MODEL_FILE", "").strip())
    # With the one-click launcher, the app owns the model process and can switch it without a restart.
    status["can_switch"] = bool(runner is not None and runner.available())
    status["switch"] = runner.status() if runner is not None else None
    return status


class _Generating:
    """Counts replies in progress, so a model is never switched in the middle of one."""

    def __init__(self):
        self._lock = threading.Lock()
        self.count = 0

    def __enter__(self):
        with self._lock:
            self.count += 1

    def __exit__(self, *_exc):
        with self._lock:
            self.count -= 1


def make_server(store: Store, model: LocalModel, port: int = 8765,
                catalog: ModelCatalog | None = None, runner=None) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(32)
    # The model choice is kept in a small JSON file beside the SQLite database, never inside it.
    catalog = catalog or ModelCatalog(store.path.parent / SETTINGS_FILE, default_runtime_dir())
    generating = _Generating()
    active: dict[str, StreamControl] = {}
    active_lock = threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        server_version = "JasonLocalAI/" + __version__

        def log_message(self, _format, *_args):
            # Requests and pasted prompts should not be copied into terminal logs.
            return

        def _common_headers(self, content_type: str, length: int | None):
            self.send_header("Content-Type", content_type)
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )

        def send_bytes(self, status: int, payload: bytes, content_type: str):
            self.send_response(status)
            self._common_headers(content_type, len(payload))
            self.end_headers()
            self.wfile.write(payload)

        def send_json(self, status: int, result: dict | list):
            self.send_bytes(status, json.dumps(result, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _host_allowed(self) -> bool:
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_json(403, {"error": "Only the local interface is permitted."})
                return False
            return True

        def do_GET(self):
            if not self._host_allowed():
                return
            route = urlsplit(self.path).path
            if route in FILES:
                filename, content_type = FILES[route]
                self.send_bytes(200, (WEB_DIR / filename).read_bytes(), content_type)
            elif route == "/api/bootstrap":
                self.send_json(200, {"version": __version__, "csrf_token": token, "local_model": model.base,
                                     "projects": store.projects(), "source_max_bytes": MAX_FILE_BYTES})
            elif route == "/api/export":
                payload = json.dumps(store.export(), ensure_ascii=False, indent=2).encode("utf-8")
                self.send_response(200)
                self._common_headers("application/json; charset=utf-8", len(payload))
                self.send_header("Content-Disposition", 'attachment; filename="LAI APPv1 - Local Data Export.json"')
                self.end_headers()
                self.wfile.write(payload)
            elif route == "/api/models":
                self.send_json(200, model_status(catalog, model, runner))
            elif route == "/api/projects":
                self.send_json(200, store.projects())
            elif route.startswith("/api/project/"):
                code, separator, source_id = route.removeprefix("/api/project/").partition("/source/")
                if separator:
                    source = store.source(code, source_id)
                    self.send_json(200 if source else 404, source or {"error": "Source not found in this project."})
                    return
                project = store.project(code)
                if project:
                    self.send_json(200, {"project": project, "ledger": store.entries(code),
                                         "messages": store.messages(code), "sources": store.sources(code)})
                else:
                    self.send_json(404, {"error": "Unknown project."})
            else:
                self.send_json(404, {"error": "Not found."})

        def _chat_request(self, payload: dict) -> tuple[str, str, list[dict]]:
            code = payload.get("project_code", "")
            project = store.project(code)
            if not project:
                raise ValueError("Unknown project.")
            prompt = payload.get("prompt", "")
            evidence = payload.get("evidence", "")
            if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 8000:
                raise ValueError("A message of 1–8,000 characters is required.")
            if not isinstance(evidence, str) or len(evidence) > 12000:
                raise ValueError("Evidence must contain no more than 12,000 characters.")
            if runner is not None and runner.switching:
                raise ModelUnavailable("The model is being switched. Wait until it is ready, then send your message again.")
            source_message = prompt.strip()
            if evidence.strip():
                source_message += "\n\n[Supplied evidence]\n" + evidence.strip()
            context = build_context(project, store.entries(code, ("accepted", "held")),
                                    store.messages(code, HISTORY_MESSAGES), prompt, evidence)
            return code, source_message, context

        def _finish_chat(self, code: str, source_message: str, reply) -> dict:
            replied_with = ""
            if reply.text:
                store.save_exchange(code, source_message, reply.text)
                replied_with = catalog.match_running(reply.model_id)
                try:
                    catalog.mark_working(replied_with)
                except OSError:
                    pass   # the exchange is saved; a busy settings file must not turn that into an error
            return {"answer": reply.text, "model": replied_with or reply.model_id,
                    "truncated": reply.truncated, "stopped": reply.stopped,
                    "history_dropped": reply.history_dropped,
                    "context_tokens": reply.context_tokens if reply.context_known else None,
                    "tokens_per_second": reply.tokens_per_second}

        def _stream_chat(self, payload: dict) -> None:
            """Reply as lines of JSON: {"type": "delta"} pieces, then one "done" or "error"."""
            code, source_message, context = self._chat_request(payload)
            request_id = payload.get("request_id", "")
            if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
                raise ValueError("A request id of 8–64 letters, digits or hyphens is required.")
            control = StreamControl()
            with active_lock:
                if request_id in active:
                    raise ValueError("That request is already running.")
                active[request_id] = control
            started = False
            client_gone = False

            def emit(event: dict) -> None:
                nonlocal started, client_gone
                if client_gone:
                    return
                try:
                    if not started:
                        started = True
                        self.send_response(200)
                        self._common_headers("application/x-ndjson; charset=utf-8", None)
                        self.end_headers()
                    self.wfile.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
                    self.wfile.flush()
                except OSError:
                    # The browser tab went away. Stop the model; what had arrived is still saved.
                    client_gone = True
                    control.stop()

            try:
                try:
                    with generating:
                        reply = model.reply(context, on_text=lambda piece: emit({"type": "delta", "text": piece}),
                                            control=control)
                    emit({"type": "done", **self._finish_chat(code, source_message, reply)})
                except (ModelUnavailable, ValueError) as exc:
                    if not started:
                        raise   # nothing was sent yet: answer with an ordinary JSON error and status
                    emit({"type": "error", "error": str(exc)})
            finally:
                with active_lock:
                    active.pop(request_id, None)

        def do_POST(self):
            if not self._host_allowed():
                return
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if self.headers.get("Origin", origin) != origin or self.headers.get("X-LAI-Token") != token:
                self.send_json(403, {"error": "Untrusted request."})
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"error": "JSON requests only."})
                return
            try:
                route = urlsplit(self.path).path
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= (MAX_SOURCE_REQUEST_BYTES if route == "/api/sources" else 30000):
                    raise ValueError("Choose a nonempty file up to 8 MiB." if route == "/api/sources"
                                     else "Request must contain at most 30 KB of JSON.")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError("JSON object required.")
                code = payload.get("project_code", "")
                if route == "/api/projects":
                    result = store.create_project(payload.get("code", ""), payload.get("title", ""))
                elif route == "/api/instructions":
                    result = store.update_instructions(code, payload.get("instructions", ""))
                elif route == "/api/ledger":
                    result = store.add_entry(code, payload.get("status", ""), payload.get("body", ""), payload.get("source", ""))
                elif route == "/api/sources":
                    if not isinstance(code, str) or not store.project(code):
                        raise ValueError("Unknown project.")
                    name = payload.get("name", "")
                    text = read_source(name, payload.get("file_base64", ""))
                    result = store.add_source(code, name, text)
                elif route == "/api/chat":
                    code, source_message, context = self._chat_request(payload)
                    with generating:
                        reply = model.reply(context)
                    result = self._finish_chat(code, source_message, reply)
                elif route == "/api/chat/stream":
                    self._stream_chat(payload)
                    return
                elif route == "/api/chat/stop":
                    with active_lock:
                        control = active.get(payload.get("request_id", "")) if isinstance(payload.get("request_id"), str) else None
                    if control is not None:
                        control.stop()
                    result = {"stopped": control is not None}
                elif route == "/api/models/select":
                    catalog.select(payload.get("file", ""))
                    result = model_status(catalog, model, runner)
                elif route == "/api/models/revert":
                    catalog.revert()
                    result = model_status(catalog, model, runner)
                elif route == "/api/models/switch":
                    if runner is None or not runner.available():
                        raise ValueError("Switching without a restart works when the app was started with "
                                         "Start Jason Local AI and LAI_MODEL_FILE is not set.")
                    if generating.count:
                        raise ValueError("Wait for the current reply to finish, or press Stop, before switching models.")
                    runner.request_switch(payload.get("file", ""))
                    result = model_status(catalog, model, runner)
                elif route == "/api/models/context":
                    catalog.set_context(payload.get("ctx_size"))
                    result = model_status(catalog, model, runner)
                elif route == "/api/models/folder":
                    catalog.set_model_dir(payload.get("model_dir", ""))
                    result = model_status(catalog, model, runner)
                else:
                    self.send_json(404, {"error": "Unknown endpoint."})
                    return
                self.send_json(200, result)
            except ModelUnavailable as exc:
                self.send_json(503, {"error": str(exc)})
            except OSError as exc:
                self.send_json(500, {"error": f"Local settings could not be saved: {exc}"})
            except (ValueError, TypeError) as exc:
                self.send_json(400, {"error": str(exc)})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    port = int(os.getenv("LAI_PORT", "8765"))
    if not 1 <= port <= 65535:
        raise SystemExit("LAI_PORT must be a valid local port.")
    store = Store(default_data_dir() / "local-ai.sqlite3")
    model = LocalModel()
    with make_server(store, model, port) as server:
        print(f"Jason Local AI {__version__}: http://127.0.0.1:{port}")
        print("All chats and records are local. No cloud provider is configured.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")

