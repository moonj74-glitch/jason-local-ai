"""Single-user, loopback-only API and static interface. No external dependencies."""

from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
from urllib.parse import parse_qs, quote, urlsplit

from . import __version__
from .citations import EVIDENCE_MARKER, check as check_citations, split_user_message
from .documents import MAX_FILE_BYTES, MAX_SOURCE_REQUEST_BYTES, read_source
from .handoff import build_packet
from .model import HISTORY_MESSAGES, LocalModel, ModelUnavailable, StreamControl, build_context
from .models import SETTINGS_FILE, ModelCatalog, default_runtime_dir
from .storage import RestoreFailed, Store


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


# The longest text the page can send (a handoff's five 4,000-character fields, or a message with its excerpts) in any
# script: up to 4 bytes a character. The limits on characters are checked where each text is used.
MAX_REQUEST_BYTES = 100_000
REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
DATA_CHANGES = frozenset({"/api/projects", "/api/instructions", "/api/ledger", "/api/ledger/update", "/api/sources",
                          "/api/conversations"})
BACKUP_NAME = re.compile(r"^LAI BACKUP \d{4}-\d{2}-\d{2} \d{6}(?:-\d{1,3})?(?: before restore)?\.sqlite3$")


def with_citation_checks(messages: list[dict]) -> list[dict]:
    """Adds a citation check to each reply, against the excerpts sent with the question before it."""
    checked, evidence = [], ""
    for message in messages:
        if message["role"] == "user":
            evidence = split_user_message(message["content"], message.get("evidence"))[1]
            checked.append(message)
        else:
            checked.append({**message, "citation_check": check_citations(message["content"], evidence)})
    return checked


def data_problem(exc: sqlite3.Error) -> str:
    """What went wrong with the saved data, in words that say what to do, with the database's own words behind them."""
    for words, plain in (("is full", "The disk is full. Make some room on it, then try again."),
                         ("locked", "Another program is using the data. Wait a moment or close that program, then try again."),
                         ("readonly", "Windows does not let this app write to its data folder.")):
        if words in str(exc):
            return f"Your data could not be read or saved. {plain} ({exc})"
    return f"Your data could not be read or saved: {exc}"


def backup_dir(store: Store) -> Path:
    return store.path.parent / "backups"


def new_backup_name(store: Store, suffix: str = "") -> str:
    stem = f"LAI BACKUP {datetime.now().strftime('%Y-%m-%d %H%M%S')}"
    name, number = f"{stem}{suffix}.sqlite3", 2
    while (backup_dir(store) / name).exists():
        name, number = f"{stem}-{number}{suffix}.sqlite3", number + 1
    return name


def list_backups(store: Store) -> list[dict]:
    folder = backup_dir(store)
    if not folder.is_dir():
        return []
    found = []
    for path in folder.iterdir():
        if not path.is_file() or not BACKUP_NAME.fullmatch(path.name):
            continue
        try:
            seen = path.stat()
        except OSError:
            continue        # removed or locked a moment ago: the rest of the list still counts
        entry = {"name": path.name, "bytes": seen.st_size, "_order": (seen.st_mtime_ns, path.name),
                 "saved_at": datetime.fromtimestamp(seen.st_mtime).strftime("%Y-%m-%d %H:%M")}
        try:
            entry.update(Store.inspect_backup(path), problem="")
        except ValueError as exc:
            entry.update(projects=None, messages=None, problem=str(exc))
        found.append(entry)
    found.sort(key=lambda item: item.pop("_order"), reverse=True)     # newest first, even within one second
    return found


def model_status(catalog: ModelCatalog, model: LocalModel, runner=None) -> dict:
    # Read the switch state first. A switch saves its settings before it reports "ready", so a "ready" read
    # here guarantees the settings read below are already up to date; the panel never shows a stale mix.
    switch = runner.status() if runner is not None else None
    running = model.describe()
    if running["ok"]:
        tokens, known = model.context_size()
        running["context_tokens"] = tokens if known else None
    status = catalog.status(running, os.getenv("LAI_MODEL_FILE", "").strip())
    # With the one-click launcher, the app owns the model process and can switch it without a restart.
    status["can_switch"] = bool(runner is not None and runner.available())
    status["switch"] = switch
    return status


class _Generating:
    """Counts replies (or changes) in progress, so a model is never switched, or a backup restored, in the middle of one."""

    def __init__(self):
        self._lock = threading.Lock()
        self.count = 0
        self.paused = False

    def __enter__(self):
        with self._lock:
            if self.paused:
                raise ValueError("A backup is being restored. Try again in a moment.")
            self.count += 1

    def __exit__(self, *_exc):
        with self._lock:
            self.count -= 1

    @contextmanager
    def paused_for(self, busy_message: str):
        """No reply may be running when this starts, and none can start until it ends."""
        with self._lock:
            if self.count:
                raise ValueError(busy_message)
            self.paused = True
        try:
            yield
        finally:
            with self._lock:
                self.paused = False


class AppServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"     # on Windows, reuse lets a second copy share a port that is already in use


def make_server(store: Store, model: LocalModel, port: int = 8766,
                catalog: ModelCatalog | None = None, runner=None) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(32)
    # The model choice is kept in a small JSON file beside the SQLite database, never inside it.
    catalog = catalog or ModelCatalog(store.path.parent / SETTINGS_FILE, default_runtime_dir())
    generating = _Generating()
    changing = _Generating()         # the same for the other changes to the data, so a restore can't lose one
    backup_lock = threading.Lock()   # one backup or restore at a time
    active: dict[str, StreamControl] = {}
    active_lock = threading.Lock()
    # What was last sent to the model in each chat. Memory only: never written to disk, gone when the app stops.
    last_sent: OrderedDict = OrderedDict()
    last_sent_lock = threading.Lock()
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

        def _refuse(self, status: int, result: dict):
            """Answer a request whose body was not read. Windows drops the connection, and the answer with it, when a
            server closes while the body is still arriving, so the body is taken in and thrown away first."""
            try:
                left = min(int(self.headers.get("Content-Length", "0")), 4 * MAX_SOURCE_REQUEST_BYTES)
                self.connection.settimeout(5)
                while left > 0 and (chunk := self.rfile.read(min(left, 65536))):
                    left -= len(chunk)
            except (ValueError, OSError):
                pass
            self.send_json(status, result)

        def _host_allowed(self) -> bool:
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self._refuse(403, {"error": "Only the local interface is permitted."})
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
                                     "projects": store.projects(), "source_max_bytes": MAX_FILE_BYTES,
                                     "recovery": store.unfinished_restore()})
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
                if not project:
                    self.send_json(404, {"error": "Unknown project."})
                    return
                wanted = parse_qs(urlsplit(self.path).query).get("conversation", [""])[0]
                conversations = store.conversations(code)
                if wanted:
                    if not wanted.isdigit() or not store.conversation(code, int(wanted)):
                        self.send_json(404, {"error": "That chat is not in this project."})
                        return
                    conversation_id = int(wanted)
                else:
                    conversation_id = conversations[0]["id"] if conversations else None
                messages = store.messages(code, conversation_id=conversation_id) if conversation_id else []
                self.send_json(200, {"project": project, "ledger": store.entries(code),
                                     "ledger_changes": store.ledger_changes(code),
                                     "conversations": conversations, "conversation_id": conversation_id,
                                     "messages": with_citation_checks(messages), "sources": store.sources(code)})
            elif route == "/api/context/last":
                query = parse_qs(urlsplit(self.path).query)
                key = (query.get("project", [""])[0], query.get("conversation", [""])[0])
                with last_sent_lock:
                    entry = last_sent.get(key)
                if entry:
                    self.send_json(200, entry)
                else:
                    self.send_json(404, {"error": "Nothing has been sent to the model in this chat since "
                                                  "Jason Local AI was started."})
            elif route == "/api/backups":
                self.send_json(200, {"folder": str(backup_dir(store)), "backups": list_backups(store),
                                     "recovery": store.unfinished_restore()})
            elif route == "/api/backups/download":
                name = parse_qs(urlsplit(self.path).query).get("name", [""])[0]
                path = backup_dir(store) / name
                if not BACKUP_NAME.fullmatch(name) or not path.is_file():
                    self.send_json(404, {"error": "Backup not found."})
                    return
                payload = path.read_bytes()
                self.send_response(200)
                self._common_headers("application/vnd.sqlite3", len(payload))
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_json(404, {"error": "Not found."})

        def _change_data(self, route: str, code, payload: dict) -> dict:
            if route == "/api/projects":
                return store.create_project(payload.get("code", ""), payload.get("title", ""))
            if route == "/api/instructions":
                return store.update_instructions(code, payload.get("instructions", ""))
            if route == "/api/ledger":
                return store.add_entry(code, payload.get("status", ""), payload.get("body", ""), payload.get("source", ""))
            if route == "/api/ledger/update":
                return store.update_entry(code, payload.get("id"), payload.get("status", ""),
                                          payload.get("body", ""), payload.get("reference", ""))
            if route == "/api/conversations":
                return store.create_conversation(code)
            if not isinstance(code, str) or not store.project(code):
                raise ValueError("Unknown project.")
            name = payload.get("name", "")
            return store.add_source(code, name, read_source(name, payload.get("file_base64", "")))

        def _restore(self, name) -> dict:
            path = backup_dir(store) / name if isinstance(name, str) else None
            if not isinstance(name, str) or not BACKUP_NAME.fullmatch(name) or not path.is_file():
                raise ValueError("Choose a backup from the list.")
            with backup_lock, generating.paused_for("Wait for the current reply to finish, or press Stop, before restoring."), \
                    changing.paused_for("Another change is being saved. Try again in a moment."):
                try:
                    Store.inspect_backup(path)
                    safety = new_backup_name(store, " before restore")
                    store.backup_to(backup_dir(store) / safety)     # so a restore can itself be undone
                except (OSError, sqlite3.Error, ValueError) as exc:
                    raise RestoreFailed(f"That backup could not be restored, so nothing was changed. ({exc})", "refused") from exc
                try:
                    store.restore_from(path, rollback=backup_dir(store) / safety)
                except RestoreFailed as exc:
                    if exc.outcome == "recovery_required":
                        with last_sent_lock:
                            last_sent.clear()       # these chats may be gone
                    raise
                with last_sent_lock:
                    last_sent.clear()
            return {"restored": name, "safety_backup": safety, "backups": list_backups(store),
                    "recovery": store.unfinished_restore()}

        def _chat_request(self, payload: dict, check_switch: bool = True) -> dict:
            """Validates a chat or regenerate request and builds what will be sent to the model."""
            code = payload.get("project_code", "")
            project = store.project(code)
            if not project:
                raise ValueError("Unknown project.")
            conversation_id = payload.get("conversation_id")
            if conversation_id is None:
                conversation_id = store.latest_conversation(code)
            elif not store.conversation(code, conversation_id) or not isinstance(conversation_id, int):
                raise ValueError("That chat is not in this project.")
            regenerate = payload.get("regenerate") is True
            reply_id = None
            if regenerate:
                last = store.last_exchange(code, conversation_id) if conversation_id else None
                if not last:
                    raise ValueError("There is no reply to regenerate in this chat.")
                source_message, reply_id, saved_evidence = last[0]["content"], last[1]["id"], last[0].get("evidence")
                prompt, evidence = split_user_message(source_message, saved_evidence)
                history = store.messages(code, HISTORY_MESSAGES + 2, conversation_id)[:-2]
            else:
                prompt = payload.get("prompt", "")
                evidence = payload.get("evidence", "")
                if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 8000:
                    raise ValueError("A message of 1–8,000 characters is required.")
                if not isinstance(evidence, str) or len(evidence) > 12000:
                    raise ValueError("Evidence must contain no more than 12,000 characters.")
                source_message, saved_evidence = prompt.strip(), None
                if evidence.strip() or EVIDENCE_MARKER in source_message:
                    saved_evidence = evidence.strip()
                    source_message += EVIDENCE_MARKER + saved_evidence
                history = store.messages(code, HISTORY_MESSAGES, conversation_id) if conversation_id else []
            if check_switch and runner is not None and runner.switching:
                raise ModelUnavailable("The model is being switched. Wait until it is ready, then send your message again.")
            context = build_context(project, store.entries(code, ("accepted", "held")), history, prompt, evidence)
            return {"code": code, "conversation_id": conversation_id, "source_message": source_message,
                    "saved_evidence": saved_evidence, "evidence": evidence, "context": context, "regenerate": regenerate, "reply_id": reply_id}

        def _finish_chat(self, job: dict, reply) -> dict:
            code, conversation_id = job["code"], job["conversation_id"]
            replied_with = ""
            if reply.text:
                cut_off = "stopped" if reply.stopped else "length" if reply.truncated else None
                if job["regenerate"]:
                    store.replace_last_reply(code, conversation_id, job["reply_id"], reply.text, cut_off)
                else:
                    conversation_id = store.save_exchange(code, job["source_message"], reply.text, conversation_id,
                                                          job["saved_evidence"], cut_off)
                replied_with = catalog.match_running(reply.model_id)
                try:
                    catalog.mark_working(replied_with)
                except OSError:
                    pass   # the exchange is saved; a busy settings file must not turn that into an error
            if reply.sent and conversation_id:
                with last_sent_lock:
                    last_sent[(code, str(conversation_id))] = {
                        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "model": reply.model_id,
                        "messages": reply.sent, "max_tokens": reply.max_tokens,
                        "prompt_tokens": reply.prompt_tokens, "history_dropped": reply.history_dropped,
                        "context_tokens": reply.context_tokens, "context_known": reply.context_known,
                        "regenerated": job["regenerate"], "stopped": reply.stopped}
                    last_sent.move_to_end((code, str(conversation_id)))
                    while len(last_sent) > 100:
                        last_sent.popitem(last=False)
            return {"answer": reply.text, "model": replied_with or reply.model_id,
                    "conversation_id": conversation_id, "regenerated": job["regenerate"],
                    "truncated": reply.truncated, "stopped": reply.stopped,
                    "history_dropped": reply.history_dropped,
                    "context_tokens": reply.context_tokens if reply.context_known else None,
                    "tokens_per_second": reply.tokens_per_second,
                    "citation_check": check_citations(reply.text, job["evidence"]) if reply.text else None}

        def _stream_chat(self, payload: dict) -> None:
            """Reply as lines of JSON: {"type": "delta"} pieces, then one "done" or "error"."""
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
                    with generating:        # until the reply is saved, so a restore can't come in between
                        job = self._chat_request(payload)
                        reply = model.reply(job["context"], on_text=lambda piece: emit({"type": "delta", "text": piece}),
                                            control=control)
                        done = self._finish_chat(job, reply)
                    emit({"type": "done", **done})
                except (ModelUnavailable, ValueError, sqlite3.Error) as exc:
                    if not started:
                        raise   # nothing was sent yet: answer with an ordinary JSON error and status
                    emit({"type": "error", "error": data_problem(exc) if isinstance(exc, sqlite3.Error) else str(exc)})
            finally:
                with active_lock:
                    active.pop(request_id, None)

        def do_POST(self):
            if not self._host_allowed():
                return
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if self.headers.get("Origin", origin) != origin or self.headers.get("X-LAI-Token") != token:
                self._refuse(403, {"error": "Untrusted request."})
                return
            if self.headers.get_content_type() != "application/json":
                self._refuse(415, {"error": "JSON requests only."})
                return
            try:
                route = urlsplit(self.path).path
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= (MAX_SOURCE_REQUEST_BYTES if route == "/api/sources" else MAX_REQUEST_BYTES):
                    self._refuse(400, {"error": "Choose a nonempty file up to 8 MiB." if route == "/api/sources"
                                       else "That is too much text for one request."})
                    return
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError("JSON object required.")
                code = payload.get("project_code", "")
                if route in DATA_CHANGES:
                    with changing:
                        result = self._change_data(route, code, payload)
                elif route == "/api/chat":
                    with generating:
                        job = self._chat_request(payload)
                        result = self._finish_chat(job, model.reply(job["context"]))
                elif route == "/api/context/preview":
                    job = self._chat_request(payload, check_switch=False)
                    result = model.preview(job["context"])
                elif route == "/api/sources/search":
                    if not isinstance(code, str) or not store.project(code):
                        raise ValueError("Unknown project.")
                    result = {"results": store.search_sources(code, payload.get("query", ""))}
                elif route == "/api/handoff/preview":
                    result = build_packet(store, code, payload)     # in memory: no model call, nothing saved
                elif route == "/api/backups/create":
                    with backup_lock:
                        name = new_backup_name(store)
                        store.backup_to(backup_dir(store) / name)
                    result = {"created": name, "folder": str(backup_dir(store)), "backups": list_backups(store)}
                elif route == "/api/backups/restore":
                    result = self._restore(payload.get("name", ""))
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
            except RestoreFailed as exc:
                self.send_json(500 if exc.outcome == "recovery_required" else 400,
                               {"error": str(exc), "restore": {"outcome": exc.outcome, "copies": exc.copies}})
            except sqlite3.Error as exc:
                self.send_json(500, {"error": data_problem(exc)})
            except OSError as exc:
                self.send_json(500, {"error": f"Local settings could not be saved: {exc}"})
            except (ValueError, TypeError) as exc:
                self.send_json(400, {"error": str(exc)})

    try:
        return AppServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        raise OSError(f"Port {port} is already in use. Jason Local AI may already be open. "
                      "Close its other window and try again.") from exc


def main():
    port = int(os.getenv("LAI_PORT", "8766"))
    if not 1 <= port <= 65535:
        raise SystemExit("LAI_PORT must be a valid local port.")
    store = Store(default_data_dir() / "local-ai.sqlite3")
    model = LocalModel()
    try:
        server = make_server(store, model, port)
    except OSError as exc:
        raise SystemExit(str(exc))
    with server:
        print(f"Jason Local AI {__version__}: http://127.0.0.1:{port}")
        print("All chats and records are local. No cloud provider is configured.")
        print("This manual start talks to a model server started separately, which is not protected by the app's "
              "key. For everyday use, start Jason Local AI with Start Jason Local AI.cmd.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")

