"""Authoritative local project records, separate from model-generated text."""

from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time

from .citations import split_user_message
from .search import chunk_text, rank


PROJECT_CODE = re.compile(r"^[A-Z][A-Z0-9-]{1,19}$")
STATUSES = frozenset({"accepted", "held", "proposed", "superseded"})


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


NEW_CHAT = "New chat"
EARLIER_CHAT = "Earlier chat"


COPY_WAIT_SECONDS = 15     # how long a copy waits for another program that is holding the database


def _copy_database(source, target: Path) -> None:
    """Copies a whole SQLite database with SQLite's own backup. A "file:" source is opened as a URI.
    The copy is one SQLite transaction: if it is interrupted, the target goes back to what it was."""
    deadline = time.monotonic() + COPY_WAIT_SECONDS

    def keep_waiting(state, _remaining, _total):
        if state in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > deadline:
            raise sqlite3.OperationalError("another program is using the database")

    src = sqlite3.connect(source, uri=str(source).startswith("file:"), timeout=10)
    try:
        dst = sqlite3.connect(target, timeout=1)
        try:
            src.backup(dst, progress=keep_waiting)
        finally:
            dst.close()
    finally:
        src.close()


def _discard(path: Path) -> None:
    """Removes a working copy. One that is still in use is left for next time: it must not change what is reported."""
    for name in (path.name, path.name + "-journal"):
        try:
            path.with_name(name).unlink(missing_ok=True)
        except OSError:
            pass


SEAL = "backup_seal"       # in a backup only: the fingerprint of everything else in it, so a changed word is noticed


def _fingerprint(path: Path, readable: bool = False) -> str | None:
    """One value for everything in a database: its schema and every row, a backup's seal left out. None when it can't be read.
    With readable=True, text that isn't valid raises instead."""
    def text(raw: bytes) -> bytes:
        if readable:
            raw.decode("utf-8")
        return raw

    whole = sha256()
    try:
        db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        try:
            db.text_factory = text
            tables = db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
            for kind, name, sql in tables:
                if name == SEAL.encode():
                    continue
                whole.update(repr((kind, name, sql)).encode())
                if kind == b"table" and not (sql or b"").upper().startswith(b"CREATE VIRTUAL"):
                    quoted = name.decode("utf-8").replace('"', '""')
                    for row in db.execute(f'SELECT * FROM "{quoted}"'):
                        whole.update(repr(row).encode())
        finally:
            db.close()
    except (OSError, sqlite3.Error):
        if readable:
            raise
        return None
    return whole.hexdigest()


def _writes(path: Path) -> int:
    """The count in a database file's header that SQLite raises each time it writes to the file. Damage doesn't."""
    with open(path, "rb") as file:
        return int.from_bytes(file.read(28)[24:], "big")


def _seal(path: Path) -> None:
    """Writes the fingerprint of a finished copy into it. SQLite has no checksum of its own for what a row says.
    The count of writes is kept with it: an earlier release can restore this copy, save to it and back it up with the
    seal still inside. That seal no longer fits, but the backup is good."""
    value = _fingerprint(path)
    if value is None:
        raise sqlite3.OperationalError("the copy could not be read back")
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("BEGIN IMMEDIATE")       # one write, so the count after it is known
        db.execute(f"DROP TABLE IF EXISTS {SEAL}")
        db.execute(f"CREATE TABLE {SEAL} (fingerprint TEXT NOT NULL, writes INTEGER NOT NULL)")
        db.execute(f"INSERT INTO {SEAL} VALUES(?,?)", (value, _writes(path) + 1))
        db.execute("COMMIT")
    finally:
        db.close()


# What each release's database holds. 0.1.6 added these together, so a file with only some of them has lost the rest.
FIRST_TABLES = frozenset({"projects", "ledger", "messages"})
ADDED_IN_0_1_6 = frozenset({"conversations", "ledger_changes", "source_passages"})
MESSAGE_COLUMNS_IN_0_1_6 = frozenset({"conversation_id", "hidden"})
MESSAGE_COLUMNS_ADDED_LATER = frozenset({"evidence", "cut_off"})     # 0.1.7 and 0.1.11
# Every record has to belong to something that is really there, in the same project.
LINKS = (
    ("ledger", "projects", "p.code = x.project_code"),
    ("messages", "projects", "p.code = x.project_code"),
    ("sources", "projects", "p.code = x.project_code"),
    ("conversations", "projects", "p.code = x.project_code"),
    ("ledger_changes", "ledger", "p.id = x.entry_id AND p.project_code = x.project_code"),
    ("source_passages", "sources", "p.id = x.source_id AND p.project_code = x.project_code"),
)


@lru_cache(maxsize=1)
def _current_schema() -> dict[str, list[tuple]]:
    """This version's own tables, as {table: [(column, type, required, in the key)]}."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        Store._prepare(db)
        names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {name: [(c["name"], c["type"], bool(c["notnull"]), bool(c["pk"])) for c in db.execute(f"PRAGMA table_info({name})")]
                for name in names}
    finally:
        db.close()


def _check_records(db: sqlite3.Connection, up_to_date: bool) -> None:
    """Raises ValueError unless the tables are those of a release this app can use, and their records are whole."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not FIRST_TABLES <= tables:
        raise ValueError("That file is not a Jason Local AI database.")
    schema = _current_schema()
    found = {name: {row[1]: bool(row[5]) for row in db.execute(f"PRAGMA table_info({name})")} for name in schema if name in tables}
    since_0_1_6 = up_to_date or ADDED_IN_0_1_6 & tables or MESSAGE_COLUMNS_IN_0_1_6 & set(found["messages"])
    missing = []
    for name, columns in schema.items():
        if name not in found:
            if since_0_1_6:
                missing.append(name)
            continue
        for column, _type, _required, key in columns:
            if name == "messages" and ((column in MESSAGE_COLUMNS_ADDED_LATER and not up_to_date)
                                       or (column in MESSAGE_COLUMNS_IN_0_1_6 and not since_0_1_6)):
                continue
            if column not in found[name] or (key and not found[name][column]):
                missing.append(f"{name}.{column}")
    if missing:
        raise ValueError(f"That backup is incomplete. Missing or altered: {', '.join(missing[:5])}"
                         + (f" and {len(missing) - 5} more." if len(missing) > 5 else "."))
    for name in found:
        wrong = [f"""typeof("{column}") <> '{kind.lower()}'""" + ("" if required or key else f' AND "{column}" IS NOT NULL')
                 for column, kind, required, key in schema[name] if column in found[name]]
        if db.execute(f"SELECT 1 FROM {name} WHERE {' OR '.join(wrong)} LIMIT 1").fetchone():
            raise ValueError(f"That backup is damaged: a record in {name} is missing something it needs.")
    links = [*LINKS]
    if "conversation_id" in found["messages"]:
        links.append(("messages", "conversations", "p.id = x.conversation_id AND p.project_code = x.project_code"))
    for name, parent, match in links:
        # Older versions could leave a message outside any chat; the upgrade gathers those.
        loose = " AND x.conversation_id IS NOT NULL" if parent == "conversations" and not up_to_date else ""
        if name in found and db.execute(f"SELECT 1 FROM {name} x WHERE NOT EXISTS (SELECT 1 FROM {parent} p WHERE {match})"
                                        f"{loose} LIMIT 1").fetchone():
            raise ValueError(f"That backup is damaged: a record in {name} belongs to nothing in {parent}.")


def _recovery_text(state: str, copies: list[str]) -> str:
    start = {"failed": "RECOVERY NEEDED. A restore failed and your earlier data could not be put back.",
             "replacing": "The app closed while a backup was being restored."}.get(state, "A restore may not have finished.")
    where = ("Your data from before it is in: " + " and ".join(copies) if copies
             else 'Look for the newest backup with "before restore" in its name')
    return (f"{start} What you see now may be from the older backup. {where}. "
            "Don't delete it. To get that data back, restore it from the backups list.")


class RestoreFailed(ValueError):
    """A restore that did not finish. `outcome` says what that means for the live data:
      refused             stopped before the live data was touched
      rolled_back         failed later, and the live data was checked to be the same as before
      recovery_required   the earlier data could not be put back; `copies` says where it is
    """

    def __init__(self, message: str, outcome: str, copies: list[str] | None = None):
        super().__init__(message)
        self.outcome = outcome
        self.copies = copies or []


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.setup()

    def setup(self) -> None:
        """Create or upgrade the schema. Safe to run on any earlier LAI database, and run again after a restore."""
        with self.connection() as db:
            self._prepare(db)

    @staticmethod
    def _prepare(db: sqlite3.Connection) -> None:
        db.execute(f"DROP TABLE IF EXISTS {SEAL}")      # data in use changes, so a seal from a backup no longer fits it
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
        Store._upgrade(db)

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
        if "cut_off" not in columns:
            # 0.1.11: why a reply has no ending, "stopped" or "length". NULL for a whole reply, and for older ones.
            db.execute("ALTER TABLE messages ADD COLUMN cut_off TEXT")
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

    def connection(self):
        return self._open(self.path)

    @staticmethod
    @contextmanager
    def _open(path: Path):
        db = sqlite3.connect(path, timeout=10)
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
                      conversation_id: int | None = None, evidence: str | None = None, cut_off: str | None = None) -> int:
        """Save one question and reply in a chat (the newest one when not given). Returns the chat id.

        evidence is the excerpt text that user_text ends with after the marker, or None when it has none.
        cut_off says why the reply has no ending ("stopped" or "length"), or None when it is whole."""
        if not self.project(code):
            raise ValueError("Unknown project.")
        if conversation_id is None:
            conversation_id = self.latest_conversation(code) or self.create_conversation(code)["id"]
        elif not self.conversation(code, conversation_id):
            raise ValueError("That chat is not in this project.")
        with self.connection() as db:
            db.executemany(
                "INSERT INTO messages(project_code,role,content,created_at,conversation_id,evidence,cut_off) VALUES(?,?,?,?,?,?,?)",
                [(code, "user", user_text, now(), conversation_id, evidence, None),
                 (code, "assistant", assistant_text, now(), conversation_id, None, cut_off)],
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

    def replace_last_reply(self, code: str, conversation_id: int, reply_id: int, text: str,
                           cut_off: str | None = None) -> None:
        """Regenerate: the old reply is hidden (kept, and still exported) and the new one takes its place.
        A new reply that was stopped doesn't take the place of the old one: then the new one is the hidden one."""
        stopped = cut_off == "stopped"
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
            if not stopped:
                db.execute("UPDATE messages SET hidden=1 WHERE id=?", (reply_id,))
            db.execute("INSERT INTO messages(project_code,role,content,created_at,conversation_id,hidden,cut_off) "
                       "VALUES(?,?,?,?,?,?,?)", (code, "assistant", text, now(), conversation_id, int(stopped), cut_off))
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
            _seal(part)
            part.replace(destination)
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def inspect_backup(path: Path, up_to_date: bool = False) -> dict:
        """Confirms a file is an intact LAI database, of this version or an earlier release. Returns {"projects": n, "messages": n} or raises ValueError."""
        try:
            db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error as exc:
            raise ValueError("That backup could not be opened.") from exc
        try:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("That backup is damaged.")
            _check_records(db, up_to_date)
            # Backups made by 0.1.10 or earlier have no seal, or one that was written over: what they say can't be checked.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (SEAL,)).fetchone():
                sealed = db.execute(f"SELECT fingerprint, writes FROM {SEAL}").fetchone()
                if not sealed or (sealed[0] != _fingerprint(path) and sealed[1] == _writes(path)):
                    raise ValueError("That backup is damaged: something in it is no longer what was saved. Choose another backup.")
            return {"projects": db.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
                    "messages": db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]}
        except sqlite3.Error as exc:
            raise ValueError("That backup could not be read.") from exc
        finally:
            db.close()

    def restore_from(self, path: Path, rollback: Path | None = None) -> None:
        """Replace the live data with a backup's contents, or raise RestoreFailed saying what state the live data is in.

        Everything that can be checked is checked first, on a side copy brought up to date beside the live database.
        The replacement is one SQLite transaction, so the live data is always the old or the new, never a mix. If
        anything is wrong afterwards, `rollback` (a copy taken just before, or one made here) is put back and compared.
        A note is kept beside the database from just before the replacement until the outcome is certain, so an
        unfinished restore is still known about after the app closes. `rollback` is never deleted when recovery fails."""
        staged = self.path.with_name(self.path.name + ".restoring")
        own = None
        try:
            try:
                if rollback is None:
                    rollback = own = self.path.with_name(self.path.name + ".before-restore")
                    self.backup_to(own)
                self._stage(Path(path), staged)
                wanted, before = _fingerprint(staged, readable=True), _fingerprint(rollback)
                if _fingerprint(self.path) != before:
                    raise ValueError("The copy of your current data does not match it. Try again.")
                earlier = self.unfinished_restore()
                copies = [*(earlier or {"copies": []})["copies"], str(Path(rollback).resolve())]
                self._write_note({"state": "replacing", "started": now(), "from": str(path), "copies": copies})
            except Exception as exc:
                raise RestoreFailed(f"That backup could not be restored, so nothing was changed. ({exc})", "refused") from exc
            try:
                _copy_database(staged, self.path)
                self.setup()
                if _fingerprint(self.path) != wanted:
                    raise ValueError("the restored data does not match the backup")
            except Exception as exc:
                failure = self._put_back(Path(rollback), before, earlier, copies, exc)
                if failure.outcome == "recovery_required":
                    own = None      # the only copy of the earlier data
                raise failure from exc
            self._write_note(None)
        finally:
            _discard(staged)
            if own is not None:
                _discard(own)

    def _stage(self, path: Path, staged: Path) -> None:
        """Makes the side copy, brings it up to date and proves this version can use it. Raises if it can't."""
        self.inspect_backup(path)
        _discard(staged)
        if staged.exists():
            raise OSError("a file left by an earlier restore is still in use")
        _copy_database(f"{path.resolve().as_uri()}?mode=ro", staged)
        Store(staged)                        # runs the schema upgrade on the copy
        self.inspect_backup(staged, up_to_date=True)
        # An empty copy of its tables, used through the app's own methods: a rule or trigger that would stop
        # the app from saving shows up here instead of after the restore.
        trial = staged.with_name(staged.name + "-trial")
        _discard(trial)
        try:
            with Store._open(staged) as db:
                db.execute("PRAGMA journal_mode=DELETE")
                made = db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND tbl_name IN "
                                  f"({','.join('?' * len(_current_schema()))}) AND name NOT LIKE 'sqlite_%' "
                                  "ORDER BY type <> 'table', type", tuple(_current_schema())).fetchall()
            with Store._open(trial) as db:
                for (sql,) in made:
                    db.execute(sql)
            try:
                Store(trial)._try_everything()
            except Exception as exc:
                raise ValueError(f"Jason Local AI could not save to it: {exc}") from exc
        finally:
            _discard(trial)

    def _try_everything(self) -> None:
        code = "TRIAL"
        self.create_project(code, "Trial")
        self.update_instructions(code, "x")
        entry = self.add_entry(code, "held", "first", "trial")
        self.update_entry(code, entry["id"], "accepted", "second", "trial")
        self.add_entry(code, "proposed", "third", "")
        chat = self.save_exchange(code, "question", "reply", None, "excerpt")
        self.replace_last_reply(code, chat, self.last_exchange(code, chat)[1]["id"], "better reply")
        source = self.add_source(code, "trial.md", "harbor lights")
        found = self.search_sources(code, "harbor")
        saved = next(p for p in self.export()["projects"] if p["code"] == code)
        if ([e["body"] for e in saved["ledger"]], len(saved["ledger_changes"]), len(saved["conversations"]),
                [m["content"] for m in saved["messages"]], [s["body"] for s in saved["sources"]],
                [f["source_id"] for f in found]) != (
                ["second", "third"], 1, 1, ["question", "reply", "better reply"], ["harbor lights"], [source["id"]]):
            raise ValueError("what was saved did not read back the same")

    def _put_back(self, rollback: Path, before: str | None, earlier: dict | None, copies: list[str],
                  cause: Exception) -> RestoreFailed:
        """After a failed replacement: make sure the live data is what it was. Says which, never assumes."""
        try:
            if before is None or _fingerprint(self.path) != before:
                _copy_database(rollback, self.path)
                if before is None or _fingerprint(self.path) != before:
                    raise ValueError("the data that was put back could not be confirmed")
        except Exception as second:
            self._write_note({"state": "failed", "started": now(), "copies": copies})
            return RestoreFailed(f"{_recovery_text('failed', copies)} ({cause}; then: {second})", "recovery_required", copies)
        try:
            with self.connection() as db:
                db.execute(f"DROP TABLE IF EXISTS {SEAL}")
        except sqlite3.Error:
            pass        # the data is back; the next start removes it
        self._write_note(earlier)
        return RestoreFailed("The restore did not finish. Your data was checked and is the same as before it started. "
                             f"({cause})", "rolled_back")

    # ---- a note about a restore whose outcome is not certain ---------------
    @property
    def _note_path(self) -> Path:
        return self.path.with_name(self.path.name + ".restore-note.json")

    def _write_note(self, note: dict | None) -> None:
        """Before the replacement a note that can't be written stops the restore. Afterwards it must not change the result."""
        part = self._note_path.with_name(self._note_path.name + ".part")
        try:
            if note is None:
                try:
                    self._note_path.unlink(missing_ok=True)
                    return
                except OSError:
                    note = {}       # it can't be deleted: say in it that nothing is unfinished
            part.write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")
            part.replace(self._note_path)
        except OSError:
            _discard(part)
            if note and note.get("state") == "replacing":
                raise

    def unfinished_restore(self) -> dict | None:
        """{"state", "copies", "message"} when a restore was cut off or could not be undone, otherwise None."""
        try:
            note = json.loads(self._note_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            note = {"state": "unreadable", "copies": []}
        if not isinstance(note, dict) or not isinstance(note.get("copies", []), list):
            note = {"state": "unreadable", "copies": []}
        if not note:
            return None
        state, copies = str(note.get("state")), [str(c) for c in note.get("copies", []) if Path(str(c)).is_file()]
        return {"state": state, "copies": copies, "message": _recovery_text(state, copies)}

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
