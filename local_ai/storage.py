"""Authoritative local project records, separate from model-generated text."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

from .citations import split_user_message
from .search import chunk_text, rank


PROJECT_CODE = re.compile(r"^[A-Z][A-Z0-9-]{1,19}$")
STATUSES = frozenset({"accepted", "held", "proposed", "superseded"})


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


NEW_CHAT = "New chat"
EARLIER_CHAT = "Earlier chat"


def _copy_database(source, target: Path) -> None:
    """Copies a whole SQLite database with SQLite's own backup. A "file:" source is opened as a URI."""
    src = sqlite3.connect(source, uri=str(source).startswith("file:"), timeout=10)
    dst = sqlite3.connect(target, timeout=10)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.setup()

    def setup(self) -> None:
        """Create or upgrade the schema. Safe to run on any earlier LAI database, and run again after a restore."""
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
            self._upgrade(db)

    @staticmethod
    def _upgrade(db: sqlite3.Connection) -> None:
        """0.1.6 and later additions. Each step changes the file only when it is actually missing."""
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_code TEXT NOT NULL REFERENCES projects(code),
                title TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_conversations_project ON conversations(project_code, id);
            CREATE TABLE IF NOT EXISTS ledger_changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id INTEGER NOT NULL REFERENCES ledger(id),
                project_code TEXT NOT NULL REFERENCES projects(code),
                from_status TEXT NOT NULL,
                to_status TEXT NOT NULL,
                from_body TEXT NOT NULL,
                to_body TEXT NOT NULL,
                from_source TEXT NOT NULL,
                to_source TEXT NOT NULL,
                reference TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ledger_changes_project ON ledger_changes(project_code, entry_id, id);
            CREATE TABLE IF NOT EXISTS source_passages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER NOT NULL REFERENCES sources(id),
                project_code TEXT NOT NULL REFERENCES projects(code),
                position INTEGER NOT NULL,
                start INTEGER NOT NULL,
                end INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_source_passages_project ON source_passages(project_code, source_id, position);
            """
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(messages)")}
        if "conversation_id" not in columns:
            db.execute("ALTER TABLE messages ADD COLUMN conversation_id INTEGER REFERENCES conversations(id)")
        if "hidden" not in columns:
            # A replaced (regenerated) reply is kept, hidden, instead of being deleted.
            db.execute("ALTER TABLE messages ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
        if "evidence" not in columns:
            # 0.1.7: a question's excerpts, also kept apart from its text. NULL for replies and older messages.
            db.execute("ALTER TABLE messages ADD COLUMN evidence TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id)")
        orphans = db.execute(
            "SELECT project_code, MIN(created_at) AS first FROM messages WHERE conversation_id IS NULL GROUP BY project_code"
        ).fetchall()
        for row in orphans:
            cursor = db.execute("INSERT INTO conversations(project_code,title,created_at) VALUES(?,?,?)",
                                (row["project_code"], EARLIER_CHAT, row["first"]))
            db.execute("UPDATE messages SET conversation_id=? WHERE project_code=? AND conversation_id IS NULL",
                       (cursor.lastrowid, row["project_code"]))
        unindexed = db.execute(
            "SELECT id, project_code, body FROM sources WHERE id NOT IN (SELECT DISTINCT source_id FROM source_passages)"
        ).fetchall()
        for row in unindexed:
            Store._index_source(db, row["id"], row["project_code"], row["body"])

    @staticmethod
    def _index_source(db: sqlite3.Connection, source_id: int, code: str, body: str) -> None:
        db.executemany(
            "INSERT INTO source_passages(source_id,project_code,position,start,end) VALUES(?,?,?,?,?)",
            [(source_id, code, position, start, end) for position, (start, end) in enumerate(chunk_text(body))],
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

    def update_entry(self, code: str, entry_id, status: str, body: str, reference: str) -> dict:
        """Change a record's status or wording. The previous version is kept in ledger_changes."""
        if not isinstance(entry_id, int) or isinstance(entry_id, bool):
            raise ValueError("Choose a record to change.")
        if not isinstance(status, str) or not isinstance(body, str) or not isinstance(reference, str):
            raise ValueError("Ledger fields must be text.")
        if status not in STATUSES:
            raise ValueError("Unknown ledger status.")
        body, reference = body.strip(), reference.strip()
        if not 1 <= len(body) <= 4000 or len(reference) > 500:
            raise ValueError("Enter a statement of 1–4,000 characters and a reference under 500 characters.")
        with self.connection() as db:
            row = db.execute("SELECT * FROM ledger WHERE id=? AND project_code=?", (entry_id, code)).fetchone()
            if not row:
                raise ValueError("That record is not in this project.")
            if row["status"] == status and row["body"] == body:
                raise ValueError("Nothing was changed.")
            if status in ("accepted", "held") and not reference:
                raise ValueError("Accepting, holding or rewording an accepted record or hold needs a source or "
                                 "approval reference for this change.")
            if row["status"] in ("accepted", "held") and not reference:
                raise ValueError("Releasing or changing an accepted record or hold needs a reference recording "
                                 "the explicit decision for this change.")
            source = row["source"]
            if reference and status in ("accepted", "held") and reference not in source:
                source = (f"{source}; {reference}" if source else reference)[:500]
            db.execute("UPDATE ledger SET status=?, body=?, source=? WHERE id=?", (status, body, source, entry_id))
            db.execute(
                "INSERT INTO ledger_changes(entry_id,project_code,from_status,to_status,from_body,to_body,"
                "from_source,to_source,reference,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (entry_id, code, row["status"], status, row["body"], body, row["source"], source, reference, now()),
            )
            return dict(db.execute("SELECT * FROM ledger WHERE id=?", (entry_id,)).fetchone())

    def ledger_changes(self, code: str) -> list[dict]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM ledger_changes WHERE project_code=? ORDER BY id", (code,)).fetchall()
            return [dict(row) for row in rows]

    # ---- chats ----------------------------------------------------------
    def conversations(self, code: str) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT c.id, c.title, c.created_at, "
                "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id AND m.hidden=0) AS message_count, "
                "(SELECT MAX(created_at) FROM messages m WHERE m.conversation_id=c.id) AS last_at "
                "FROM conversations c WHERE c.project_code=? ORDER BY c.id DESC", (code,),
            ).fetchall()
            return [dict(row) for row in rows]

    def conversation(self, code: str, conversation_id) -> dict | None:
        if isinstance(conversation_id, bool) or not isinstance(conversation_id, (int, str)):
            return None
        with self.connection() as db:
            row = db.execute("SELECT * FROM conversations WHERE id=? AND project_code=?",
                             (conversation_id, code)).fetchone()
            return dict(row) if row else None

    def latest_conversation(self, code: str) -> int | None:
        """The newest chat in a project, or None. Reading never creates one."""
        with self.connection() as db:
            row = db.execute("SELECT MAX(id) AS id FROM conversations WHERE project_code=?", (code,)).fetchone()
            return row["id"]

    def create_conversation(self, code: str) -> dict:
        if not self.project(code):
            raise ValueError("Unknown project.")
        with self.connection() as db:
            latest = db.execute(
                "SELECT c.id FROM conversations c WHERE c.project_code=? AND c.id=(SELECT MAX(id) FROM conversations "
                "WHERE project_code=?) AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id=c.id)",
                (code, code)).fetchone()
            if latest:      # the newest chat is still empty: reuse it instead of piling up empty chats
                return dict(db.execute("SELECT * FROM conversations WHERE id=?", (latest["id"],)).fetchone())
            cursor = db.execute("INSERT INTO conversations(project_code,title,created_at) VALUES(?,?,?)",
                                (code, NEW_CHAT, now()))
            return dict(db.execute("SELECT * FROM conversations WHERE id=?", (cursor.lastrowid,)).fetchone())

    def messages(self, code: str, limit: int | None = None, conversation_id: int | None = None,
                 include_hidden: bool = False) -> list[dict]:
        """A project's messages, oldest first. With conversation_id, one chat only. Replaced replies are left out."""
        where, values = "project_code=?", [code]
        if conversation_id is not None:
            where += " AND conversation_id=?"
            values.append(conversation_id)
        if not include_hidden:
            where += " AND hidden=0"
        with self.connection() as db:
            if limit is None:
                rows = db.execute(f"SELECT * FROM messages WHERE {where} ORDER BY id", values).fetchall()
            else:
                rows = db.execute(
                    f"SELECT * FROM (SELECT * FROM messages WHERE {where} ORDER BY id DESC LIMIT ?) ORDER BY id",
                    (*values, limit),
                ).fetchall()
            return [dict(r) for r in rows]

    def save_exchange(self, code: str, user_text: str, assistant_text: str,
                      conversation_id: int | None = None, evidence: str | None = None) -> int:
        """Save one question and reply in a chat (the newest one when not given). Returns the chat id.

        evidence is the excerpt text that user_text ends with after the marker, or None when it has none."""
        if not self.project(code):
            raise ValueError("Unknown project.")
        if conversation_id is None:
            conversation_id = self.latest_conversation(code) or self.create_conversation(code)["id"]
        elif not self.conversation(code, conversation_id):
            raise ValueError("That chat is not in this project.")
        with self.connection() as db:
            db.executemany(
                "INSERT INTO messages(project_code,role,content,created_at,conversation_id,evidence) VALUES(?,?,?,?,?,?)",
                [(code, "user", user_text, now(), conversation_id, evidence),
                 (code, "assistant", assistant_text, now(), conversation_id, None)],
            )
            title = db.execute("SELECT title FROM conversations WHERE id=?", (conversation_id,)).fetchone()["title"]
            if title == NEW_CHAT:
                prompt = " ".join(split_user_message(user_text, evidence)[0].split())
                db.execute("UPDATE conversations SET title=? WHERE id=?",
                           (prompt[:60] + ("…" if len(prompt) > 60 else "") or NEW_CHAT, conversation_id))
        return conversation_id

    def last_exchange(self, code: str, conversation_id: int) -> tuple[dict, dict] | None:
        """The last question and its reply in a chat, if the chat ends with a reply."""
        visible = self.messages(code, 2, conversation_id)
        if len(visible) == 2 and visible[0]["role"] == "user" and visible[1]["role"] == "assistant":
            return visible[0], visible[1]
        return None

    def replace_last_reply(self, code: str, conversation_id: int, reply_id: int, text: str) -> None:
        """Regenerate: the old reply is hidden (kept, and still exported) and the new one takes its place."""
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT id FROM messages WHERE conversation_id=? AND project_code=? AND hidden=0 "
                              "ORDER BY id DESC LIMIT 1", (conversation_id, code)).fetchone()
            if not last or last["id"] != reply_id:
                db.rollback()
                raise ValueError("The chat changed while the reply was being written. Nothing was replaced.")
            db.execute("UPDATE messages SET hidden=1 WHERE id=?", (reply_id,))
            db.execute("INSERT INTO messages(project_code,role,content,created_at,conversation_id) VALUES(?,?,?,?,?)",
                       (code, "assistant", text, now(), conversation_id))
            db.commit()
        finally:
            db.close()

    def add_source(self, code: str, name: str, body: str) -> dict:
        digest = sha256(body.encode("utf-8")).hexdigest()
        with self.connection() as db:
            cursor = db.execute(
                "INSERT INTO sources(project_code,name,body,text_digest,created_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(project_code,name,text_digest) DO NOTHING",
                (code, name, body, digest, now()),
            )
            if cursor.rowcount:
                self._index_source(db, cursor.lastrowid, code, body)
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

    def passage(self, code: str, source_id, position) -> dict | None:
        """One saved passage with its source's details, only if both belong to project `code`."""
        with self.connection() as db:
            row = db.execute(
                "SELECT p.source_id, p.position, p.start, p.end, s.name, s.text_digest, s.created_at, "
                "substr(s.body, p.start + 1, p.end - p.start) AS text "
                "FROM source_passages p JOIN sources s ON s.id = p.source_id "
                "WHERE p.project_code=? AND s.project_code=? AND p.source_id=? AND p.position=?",
                (code, code, source_id, position),
            ).fetchone()
            return dict(row) if row else None

    def search_sources(self, code: str, query: str, limit: int = 5) -> list[dict]:
        """The passages in this project's saved sources that best match `query`. Other projects are never read."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Enter words to search for.")
        if len(query) > 8000:
            raise ValueError("Search with at most 8,000 characters.")
        with self.connection() as db:
            # Bodies are read once and sliced here: SQLite's substr() rescans a long body for every passage.
            bodies = {row["id"]: row["body"] for row in db.execute(
                "SELECT id, body FROM sources WHERE project_code=?", (code,))}
            rows = db.execute(
                "SELECT p.source_id, p.position, p.start, p.end, s.name "
                "FROM source_passages p JOIN sources s ON s.id = p.source_id "
                "WHERE p.project_code=? AND s.project_code=? ORDER BY p.source_id, p.position", (code, code),
            ).fetchall()
        passages = [{**row, "text": bodies[row["source_id"]][row["start"]:row["end"]]} for row in map(dict, rows)]
        return rank(query, passages, limit)

    # ---- backup and restore ---------------------------------------------
    def backup_to(self, destination: Path) -> None:
        """A consistent copy, taken with SQLite's own backup, safe while the app is running.
        It is written under a temporary name first, so an interrupted backup never looks like a finished one."""
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_name(destination.name + ".part")
        try:
            _copy_database(self.path, part)
            part.replace(destination)
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def inspect_backup(path: Path) -> dict:
        """Confirms a file is an intact LAI database. Returns {"projects": n, "messages": n} or raises ValueError."""
        try:
            db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error as exc:
            raise ValueError("That backup could not be opened.") from exc
        try:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("That backup is damaged.")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"projects", "ledger", "messages"} <= tables:
                raise ValueError("That file is not a Jason Local AI database.")
            return {"projects": db.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
                    "messages": db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]}
        except sqlite3.Error as exc:
            raise ValueError("That backup could not be read.") from exc
        finally:
            db.close()

    def restore_from(self, path: Path, rollback: Path | None = None) -> None:
        """Replace the live data with a backup's contents. The backup is copied and brought up to date beside
        the live database first, so a backup that cannot be read or upgraded never touches the live data.
        If replacing the live data still fails, the `rollback` copy (taken just before) is put back."""
        self.inspect_backup(path)
        staged = self.path.with_name(self.path.name + ".restoring")
        try:
            staged.unlink(missing_ok=True)
            _copy_database(f"{Path(path).resolve().as_uri()}?mode=ro", staged)
            Store(staged)                        # runs the schema upgrade on the copy
            self.inspect_backup(staged)
            try:
                _copy_database(staged, self.path)
                self.setup()
            except (OSError, sqlite3.Error):
                if rollback is None:
                    raise
                _copy_database(rollback, self.path)
                self.setup()
                raise
        finally:
            staged.unlink(missing_ok=True)

    def export(self) -> dict:
        projects = self.projects()
        return {
            "format": "jason-local-ai-v1",
            "exported_at": now(),
            "projects": [
                {**p, "ledger": self.entries(p["code"]), "ledger_changes": self.ledger_changes(p["code"]),
                 "conversations": self.conversations(p["code"]),
                 "messages": self.messages(p["code"], include_hidden=True),
                 "sources": self.sources(p["code"], include_body=True)}
                for p in projects
            ],
        }
