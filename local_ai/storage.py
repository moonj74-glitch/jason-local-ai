"""Authoritative local project records, separate from model-generated text."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import sqlite3


PROJECT_CODE = re.compile(r"^[A-Z][A-Z0-9-]{1,19}$")
STATUSES = frozenset({"accepted", "held", "proposed", "superseded"})


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    code TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    instructions TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_code TEXT NOT NULL REFERENCES projects(code),
                    status TEXT NOT NULL CHECK(status IN ('accepted','held','proposed','superseded')),
                    body TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ledger_project ON ledger(project_code, id);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_code TEXT NOT NULL REFERENCES projects(code),
                    role TEXT NOT NULL CHECK(role IN ('user','assistant')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_project ON messages(project_code, id);
                CREATE TABLE IF NOT EXISTS sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_code TEXT NOT NULL REFERENCES projects(code),
                    name TEXT NOT NULL,
                    body TEXT NOT NULL,
                    text_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(project_code, name, text_digest)
                );
                """
            )
            db.execute(
                "INSERT OR IGNORE INTO projects(code,title,instructions,created_at) VALUES(?,?,?,?)",
                ("GENERAL", "General", "", now()),
            )

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def projects(self) -> list[dict]:
        with self.connection() as db:
            return [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY code")]

    def project(self, code: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM projects WHERE code=?", (code,)).fetchone()
            return dict(row) if row else None

    def create_project(self, code: str, title: str) -> dict:
        if not isinstance(code, str) or not PROJECT_CODE.fullmatch(code):
            raise ValueError("Project code must be 2–20 uppercase letters, numbers, or hyphens, starting with a letter.")
        if not isinstance(title, str):
            raise ValueError("Project title must be text.")
        title = title.strip()
        if not 1 <= len(title) <= 120:
            raise ValueError("Project title must contain 1–120 characters.")
        with self.connection() as db:
            try:
                db.execute("INSERT INTO projects(code,title,instructions,created_at) VALUES(?,?,?,?)", (code, title, "", now()))
            except sqlite3.IntegrityError as exc:
                raise ValueError("That project code already exists.") from exc
        return self.project(code)

    def update_instructions(self, code: str, instructions: str) -> dict:
        if not isinstance(instructions, str):
            raise ValueError("Project instructions must be text.")
        if len(instructions) > 12000:
            raise ValueError("Instructions may contain at most 12,000 characters.")
        with self.connection() as db:
            result = db.execute("UPDATE projects SET instructions=? WHERE code=?", (instructions, code))
            if not result.rowcount:
                raise ValueError("Unknown project.")
        return self.project(code)

    def add_entry(self, code: str, status: str, body: str, source: str) -> dict:
        if not self.project(code):
            raise ValueError("Unknown project.")
        if not isinstance(status, str) or not isinstance(body, str) or not isinstance(source, str):
            raise ValueError("Ledger fields must be text.")
        if status not in STATUSES:
            raise ValueError("Unknown ledger status.")
        if not 1 <= len(body.strip()) <= 4000 or len(source) > 500:
            raise ValueError("Enter a statement of 1–4,000 characters and a source under 500 characters.")
        if status in ("accepted", "held") and not source.strip():
            raise ValueError("Accepted decisions and holds require a source or approval reference.")
        with self.connection() as db:
            cursor = db.execute(
                "INSERT INTO ledger(project_code,status,body,source,created_at) VALUES(?,?,?,?,?)",
                (code, status, body.strip(), source.strip(), now()),
            )
            row = db.execute("SELECT * FROM ledger WHERE id=?", (cursor.lastrowid,)).fetchone()
            return dict(row)

    def entries(self, code: str, statuses: tuple[str, ...] | None = None) -> list[dict]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM ledger WHERE project_code=? ORDER BY id", (code,)).fetchall()
            return [dict(row) for row in rows if statuses is None or row["status"] in statuses]

    def messages(self, code: str, limit: int | None = None) -> list[dict]:
        with self.connection() as db:
            if limit is None:
                rows = db.execute("SELECT * FROM messages WHERE project_code=? ORDER BY id", (code,)).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM (SELECT * FROM messages WHERE project_code=? ORDER BY id DESC LIMIT ?) ORDER BY id",
                    (code, limit),
                ).fetchall()
            return [dict(r) for r in rows]

    def save_exchange(self, code: str, user_text: str, assistant_text: str) -> None:
        if not self.project(code):
            raise ValueError("Unknown project.")
        with self.connection() as db:
            db.executemany(
                "INSERT INTO messages(project_code,role,content,created_at) VALUES(?,?,?,?)",
                [(code, "user", user_text, now()), (code, "assistant", assistant_text, now())],
            )

    def add_source(self, code: str, name: str, body: str) -> dict:
        digest = sha256(body.encode("utf-8")).hexdigest()
        with self.connection() as db:
            db.execute(
                "INSERT INTO sources(project_code,name,body,text_digest,created_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(project_code,name,text_digest) DO NOTHING",
                (code, name, body, digest, now()),
            )
            row = db.execute(
                "SELECT id,name,created_at,length(body) AS characters FROM sources "
                "WHERE project_code=? AND name=? AND text_digest=?", (code, name, digest),
            ).fetchone()
            return dict(row)

    def sources(self, code: str, include_body: bool = False) -> list[dict]:
        fields = "id, name, created_at, " + ("body" if include_body else "length(body) AS characters")
        with self.connection() as db:
            rows = db.execute(
                f"SELECT {fields} FROM sources WHERE project_code=? ORDER BY id DESC", (code,),
            )
            return [dict(row) for row in rows]

    def source(self, code: str, source_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT id,name,body,created_at FROM sources WHERE project_code=? AND id=?", (code, source_id),
            ).fetchone()
            return dict(row) if row else None

    def export(self) -> dict:
        projects = self.projects()
        return {
            "format": "jason-local-ai-v1",
            "exported_at": now(),
            "projects": [
                {**p, "ledger": self.entries(p["code"]), "messages": self.messages(p["code"]),
                 "sources": self.sources(p["code"], include_body=True)}
                for p in projects
            ],
        }
