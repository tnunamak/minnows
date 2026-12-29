"""Durable local-only storage for normalized ``convo`` sessions.

The CLI owns harness discovery and parsing.  This module owns the SQLite schema and
the replacement rules: a successfully parsed changed source atomically replaces its
old snapshot; a failed parse never does.  Keeping that state transition here gives
callers one small, vendorable boundary instead of SQLite policy scattered through
the command handlers.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
import stat
import unicodedata
import fcntl
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


SCHEMA_VERSION = 3
# How the reason of a partial source starts when its harness writes something convo no longer reads.
UNKNOWN_FORMAT = "unrecognized format"
DEFAULT_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "minnows" / "convo"
DEFAULT_MAX_SOURCE_BYTES = 64 * 1024 * 1024
SYNC_BATCH_SIZE = 250
INSERT_ROWS = 160  # six values each, under the 999 parameters an older SQLite allows in a statement
SYNC_BATCH_MESSAGE_BYTES = 8 * 1024 * 1024


# User text that the unfiltered views have always left out because it contains a client's marker.
# It has its own table, so that ``--from-user`` can show it and every other query stays as it was.
# ``ordinal`` is that of the next message in ``messages``.
# The trigger drops the texts of a source whenever its messages are replaced, also by an older convo.
HELD_SQL = (
    """CREATE TABLE IF NOT EXISTS held_user_texts (
        id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL, text TEXT NOT NULL, message_ts TEXT, channel TEXT)""",
    "CREATE INDEX IF NOT EXISTS held_user_texts_source ON held_user_texts(source_id)",
    """CREATE TRIGGER IF NOT EXISTS held_user_texts_replaced AFTER UPDATE OF content_hash ON source_files BEGIN
        DELETE FROM held_user_texts WHERE source_id = old.id;
    END""",
)


class LedgerSchemaError(ValueError):
    pass


class LedgerBusyError(ValueError):
    pass


@dataclass(frozen=True)
class Message:
    role: str
    text: str
    timestamp: Optional[str]
    channel: Optional[str] = None    # how a user message arrived; see convo_sender.py
    agent_note: bool = False         # the app marked this message as an agent's
    held: bool = False               # the unfiltered views leave this text out; see HELD_SQL


@dataclass(frozen=True)
class ParsedSource:
    harness: str
    path: str
    size: int
    mtime_ns: int
    device: int
    inode: int
    ctime_ns: int
    session_id: str
    project: Optional[str]
    messages: Iterable[Message]
    source_status: str = "present"
    parser_error: Optional[str] = None


def search_terms(text: str) -> set[str]:
    """Word terms, folded the way the FTS index folds them (case and accents)."""
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return set(re.findall(r"[^\W_]+", folded.casefold(), flags=re.UNICODE))


# Words that say nothing about the subject of a question, so ranking on them only adds noise.
_COMMON_WORDS = frozenset("""
    a about an and any are as at be been but by can could d did do does for from had has have he her his i
    if in into is it its just ll m me my no not of on once or our out over re s she so some something t that
    the their them then there they this to too up us use used using ve was we were what when where which who
    whose why will with would you your
""".split())
# The words people use to ask for an earlier conversation, as opposed to what it was about.
_RECALL_WORDS = frozenset("""
    agent agents already also before chat claude codex conversation conversations convo discuss discussed
    earlier find logs long maybe old past previous recall recently remember said search session sessions
    talk talked thought thread told
""".split())
# How many ranked messages ``find`` reads, and how it adds up those of one conversation.
FIND_MESSAGES = 600
FIND_PER_CONVERSATION = 10
FIND_DECAY = 0.7


def question_query(question: str) -> Optional[str]:
    """An FTS query that any one word of the question satisfies; adjacent words count as a unit too."""
    clauses = [re.findall(r"[^\W_]+", part) for part in re.split(r"[^\w\s'’/-]+", question.casefold())]
    words = [word for clause in clauses for word in clause]
    subject = ([w for w in words if w not in _COMMON_WORDS and w not in _RECALL_WORDS]
               or [w for w in words if w not in _COMMON_WORDS] or words)
    pairs = [f"{a} {b}" for clause in clauses for a, b in zip(clause, clause[1:])
             if a not in _COMMON_WORDS and b not in _COMMON_WORDS]
    return " OR ".join(f'"{term}"' for term in dict.fromkeys(subject + pairs)) or None


@contextmanager
def open_for_reading():
    """The existing ledger as one snapshot, or None.  Never creates, migrates, or writes one."""
    db_path = data_dir_from_environment() / "ledger.sqlite3"
    if not db_path.exists():
        yield None
        return
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")        # a sync may commit while we read; all queries see one state
        reader = LedgerReader(conn)
        usable = reader.records_senders()
    except sqlite3.Error:
        yield None                   # a direct read of the logs still answers the question
        return
    try:
        yield reader if usable else None
    finally:
        conn.close()


_USER_MESSAGES = "SELECT text, message_ts, channel FROM messages WHERE source_id = ? AND role = 'user'"


class LedgerReader:
    """The few read-only queries that ``--from-user`` needs."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def records_senders(self) -> bool:
        """The trigger is the last thing that an upgrade adds."""
        return self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'held_user_texts_replaced'").fetchone() is not None

    def marks_since(self) -> Optional[str]:
        """Time of the first message this machine's app marked as an agent's."""
        row = self._conn.execute("SELECT value FROM sender_facts WHERE key = 'marks_since'").fetchone()
        return row["value"] if row else None

    def user_message_sources(self) -> dict:
        """Sources whose stored rows are those of the file that the row describes.

        A partial or pending source can keep the rows of an older file, so it is not among them.
        """
        return {row["path"]: row for row in self._conn.execute(
            "SELECT id, path, size, mtime_ns, CAST(device AS INTEGER) AS device, CAST(inode AS INTEGER) AS inode, "
            "session_id, project, content_hash, policy_version FROM source_files "
            "WHERE source_status IN ('present', 'skipped')")}

    def load_pages(self, source_ids: list[int]) -> None:
        """Read the user messages of many sources once, in parallel, and drop them.

        From a cold disk, thousands of lookups one after the other take most of the time of a
        filtered read.  This only fills the system's file cache: the answer still comes from
        this reader's own snapshot, so a sync that commits in between cannot mix into it.
        """
        path = next(row["file"] for row in self._conn.execute("PRAGMA database_list") if row["name"] == "main")

        def read(part: list[int]) -> None:
            try:
                with contextlib.closing(sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True)) as conn:
                    for source_id in part:
                        for _ in conn.execute(_USER_MESSAGES, (source_id,)):
                            pass
            except sqlite3.Error:
                pass                     # the real read reports what is wrong

        source_ids = sorted(source_ids)
        size = max(50, len(source_ids) // 32 + 1)
        parts = [source_ids[start:start + size] for start in range(0, len(source_ids), size)]
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(read, parts))

    def user_messages(self, source_id: int) -> list:
        return [(row["text"], row["message_ts"], row["channel"]) for row in self._conn.execute(
            "SELECT text, message_ts, channel, ordinal, 1 AS kept, id FROM messages WHERE source_id = ? AND role = 'user' "
            "UNION ALL SELECT text, message_ts, channel, ordinal, 0, id FROM held_user_texts WHERE source_id = ? "
            "ORDER BY ordinal, kept, id", (source_id, source_id))]


def data_dir_from_environment() -> Path:
    """Return the owner-controlled ledger location (overrideable for tests)."""
    override = os.environ.get("CONVO_DATA_DIR")
    return Path(override).expanduser() if override else DEFAULT_DATA_HOME


def max_source_bytes_from_environment() -> int:
    """Return the full-parser safety cap; tests may lower it with an env override."""
    raw = os.environ.get("CONVO_MAX_SOURCE_BYTES")
    if raw is None:
        return DEFAULT_MAX_SOURCE_BYTES
    try:
        limit = int(raw)
    except ValueError as exc:
        raise ValueError("CONVO_MAX_SOURCE_BYTES must be a positive integer") from exc
    if limit < 1:
        raise ValueError("CONVO_MAX_SOURCE_BYTES must be a positive integer")
    return limit


def _completeness(status: str) -> str:
    # The ledger retains only normalized text, never an exact raw-event replay.
    if status == "present":
        return "normalized_snapshot_source_present"
    if status == "missing":
        return "normalized_snapshot_source_missing"
    if status == "partial":
        return "partial_normalized_snapshot_source_present"
    if status == "pending":
        return "pending_normalized_snapshot_source_present"
    if status == "live":
        return "live_normalized_snapshot_source_present"
    if status == "skipped":
        return "no_normalized_messages_source_present"
    return "normalized_snapshot_source_unavailable"


def _require_private_mode(path: Path, mode: int) -> None:
    try:
        path.chmod(mode)
    except OSError as exc:
        if stat.S_IMODE(path.stat().st_mode) != mode:
            raise PermissionError(f"Could not make ledger path private: {path}") from exc


class Ledger:
    """SQLite-backed session snapshots with idempotent source synchronization."""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = data_dir or data_dir_from_environment()
        self.db_path = self.data_dir / "ledger.sqlite3"
        self.lock_path = self.data_dir / "sync.lock"
        self._conn: Optional[sqlite3.Connection] = None
        self._batch_active = False

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        self.close()

    def close(self) -> None:
        """Release this command's SQLite handle deterministically."""
        if self._conn is not None:
            if self._batch_active:
                self._conn.rollback()
                self._batch_active = False
            self._conn.close()
            self._conn = None

    def begin_batch(self) -> None:
        """Start one bounded sync batch; completed earlier batches stay durable."""
        if not self._batch_active:
            self._connect().execute("BEGIN IMMEDIATE")
            self._batch_active = True

    def commit_batch(self) -> None:
        if self._batch_active:
            self._connect().commit()
            self._batch_active = False

    def rollback_batch(self) -> None:
        """Abort only the active bounded write batch; keep the connection usable."""
        if self._batch_active:
            self._connect().rollback()
            self._batch_active = False

    def _write(self, operation):
        conn = self._connect()
        if self._batch_active:
            return operation(conn)
        with conn:
            return operation(conn)

    def _connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _require_private_mode(self.data_dir, 0o700)
        try:
            fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        _require_private_mode(self.db_path, 0o600)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            self._migrate(conn)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
        except Exception:
            conn.close()
            raise
        self._conn = conn
        return self._conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        current_version = conn.execute("PRAGMA user_version").fetchone()[0]
        if current_version > SCHEMA_VERSION:
            raise LedgerSchemaError(
                f"ledger schema version {current_version} is newer than supported version {SCHEMA_VERSION}"
            )
        if current_version == SCHEMA_VERSION:
            Ledger._add_sender_columns(conn)
            return
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS source_files (
                id INTEGER PRIMARY KEY,
                harness TEXT NOT NULL,
                path TEXT NOT NULL UNIQUE,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                device INTEGER,
                inode INTEGER,
                ctime_ns INTEGER,
                content_hash TEXT,
                source_status TEXT NOT NULL DEFAULT 'present',
                parser_error TEXT,
                parser_version TEXT NOT NULL DEFAULT '',
                policy_version TEXT NOT NULL DEFAULT '',
                source_cap INTEGER,
                session_id TEXT,
                project TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY,
                source_id INTEGER NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                text TEXT NOT NULL,
                message_ts TEXT,
                UNIQUE(source_id, ordinal)
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                text, content='messages', content_rowid='id'
            );
            CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
                INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
            END;
            CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, text)
                VALUES ('delete', old.id, old.text);
            END;
            CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, text)
                VALUES ('delete', old.id, old.text);
                INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
            END;
        """)
        existing_columns = {row["name"] for row in conn.execute("PRAGMA table_info(source_files)")}
        for column in ("device", "inode", "ctime_ns", "parser_version", "policy_version", "source_cap"):
            if column not in existing_columns:
                kind = "INTEGER" if column == "source_cap" else "TEXT"
                conn.execute(f"ALTER TABLE source_files ADD COLUMN {column} {kind}")
        Ledger._add_sender_columns(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @staticmethod
    def _add_sender_columns(conn: sqlite3.Connection) -> None:
        """Purely additive, so the schema version stays and an older convo can still use the file."""
        if LedgerReader(conn).records_senders():
            return
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS sender_facts (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            try:
                conn.execute("ALTER TABLE messages ADD COLUMN channel TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):   # it is there already
                    raise
            for statement in HELD_SQL:
                conn.execute(statement)

    @contextmanager
    def sync_lock(self):
        """Fail fast rather than let simultaneous syncs race source-state transitions."""
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise LedgerBusyError("another convo sync is already running") from exc
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def current_source_outcome(self, harness: str, path: Path, stat_result, parser_version: str,
                               policy_version: str, source_cap: Optional[int]) -> Optional[dict]:
        row = self._connect().execute(
            "SELECT size, mtime_ns, device, inode, ctime_ns, source_status, parser_error, parser_version, "
            "policy_version, source_cap "
            "FROM source_files WHERE harness = ? AND path = ?",
            (harness, str(path)),
        ).fetchone()
        if (
            row and row["size"] == stat_result.st_size and row["mtime_ns"] == stat_result.st_mtime_ns
            and row["device"] == stat_result.st_dev and row["inode"] == stat_result.st_ino
            and row["ctime_ns"] == stat_result.st_ctime_ns
            and row["parser_version"] == parser_version and row["policy_version"] == policy_version
            and row["source_cap"] == source_cap
        ):
            # Discovery is direct evidence that a previously missing physical path is
            # present again, even if inode and timestamps happen to be unchanged.
            if row["source_status"] not in ("missing", "live"):
                return {"source_status": row["source_status"], "parser_error": row["parser_error"]}
        return None

    def current_source_status(self, harness: str, path: Path, stat_result, parser_version: str,
                              policy_version: str, source_cap: Optional[int]) -> Optional[str]:
        outcome = self.current_source_outcome(harness, path, stat_result, parser_version, policy_version, source_cap)
        return outcome["source_status"] if outcome else None

    def source_is_current(self, harness: str, path: Path, stat_result, parser_version: str,
                          policy_version: str, source_cap: Optional[int]) -> bool:
        """Compatibility boolean for callers that only need cache membership."""
        return self.current_source_status(harness, path, stat_result, parser_version, policy_version, source_cap) is not None

    @staticmethod
    def hash_file(path: Path) -> str:
        """Hash a source without holding a large session log in memory."""
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    def replace_source(self, source: ParsedSource, content_hash: str, parser_version: str = "",
                       policy_version: str = "", source_cap: Optional[int] = None) -> None:
        """Atomically replace a source snapshot after parsing has already succeeded."""
        def replace(conn):
            conn.execute("SAVEPOINT replace_source")
            try:
                self._replace_source_rows(conn, source, content_hash, parser_version, policy_version, source_cap)
            except Exception:
                conn.execute("ROLLBACK TO replace_source")
                conn.execute("RELEASE replace_source")
                raise
            conn.execute("RELEASE replace_source")
        self._write(replace)

    @staticmethod
    def _replace_source_rows(conn: sqlite3.Connection, source: ParsedSource, content_hash: str,
                             parser_version: str, policy_version: str, source_cap: Optional[int]) -> None:
        existing = conn.execute("SELECT id FROM source_files WHERE path = ?", (source.path,)).fetchone()
        if existing:
            source_id = existing["id"]
            conn.execute("DELETE FROM messages WHERE source_id = ?", (source_id,))
            conn.execute("""
                UPDATE source_files SET harness = ?, size = ?, mtime_ns = ?, device = ?, inode = ?,
                    ctime_ns = ?, content_hash = ?,
                    source_status = ?, parser_error = ?, parser_version = ?, policy_version = ?, source_cap = ?,
                    session_id = ?, project = ?,
                    updated_at = CURRENT_TIMESTAMP WHERE id = ?
            """, (source.harness, source.size, source.mtime_ns, source.device, source.inode,
                  source.ctime_ns, content_hash, source.source_status, source.parser_error,
                  parser_version, policy_version, source_cap, source.session_id, source.project, source_id))
        else:
            cursor = conn.execute("""
                INSERT INTO source_files(harness, path, size, mtime_ns, device, inode, ctime_ns,
                    content_hash, source_status, parser_error, parser_version, policy_version, source_cap,
                    session_id, project)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (source.harness, source.path, source.size, source.mtime_ns, source.device,
                  source.inode, source.ctime_ns, content_hash, source.source_status, source.parser_error,
                  parser_version, policy_version, source_cap, source.session_id, source.project))
            source_id = cursor.lastrowid
        rows = []
        first_note = None

        def insert(rows: list) -> None:
            # One statement for many rows. The full-text index is fed by a trigger, and SQLite writes
            # that index out at the end of each statement, so a row a statement costs twice the time.
            conn.execute("INSERT INTO messages(source_id, ordinal, role, text, message_ts, channel) VALUES "
                         + ",".join(["(?,?,?,?,?,?)"] * len(rows)), [value for row in rows for value in row])

        ordinal = 0
        for message in source.messages:
            if message.held:
                conn.execute("INSERT INTO held_user_texts(source_id, ordinal, text, message_ts, channel) "
                             "VALUES (?, ?, ?, ?, ?)",
                             (source_id, ordinal, message.text, message.timestamp, message.channel))
            else:
                rows.append((source_id, ordinal, message.role, message.text, message.timestamp, message.channel))
                ordinal += 1
            if message.agent_note and message.timestamp and (first_note is None or message.timestamp < first_note):
                first_note = message.timestamp
            if len(rows) >= INSERT_ROWS:
                insert(rows)
                rows.clear()
        if rows:
            insert(rows)
        if first_note:
            conn.execute("INSERT INTO sender_facts(key, value) VALUES ('marks_since', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = min(value, excluded.value)", (first_note,))

    def record_parse_failure(self, harness: str, path: Path, stat_result, error: Exception,
                             parser_version: str = "", policy_version: str = "",
                             source_cap: Optional[int] = None) -> None:
        """Record failure metadata without touching the last known-good message rows."""
        detail = (str(error).splitlines() or [type(error).__name__])[0][:500]
        def record(conn):
            conn.execute("""
                INSERT INTO source_files(harness, path, size, mtime_ns, device, inode, ctime_ns,
                    source_status, parser_error, parser_version, policy_version, source_cap)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'corrupt', ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET harness = excluded.harness, size = excluded.size,
                    mtime_ns = excluded.mtime_ns, device = excluded.device, inode = excluded.inode,
                    ctime_ns = excluded.ctime_ns, source_status = 'corrupt',
                    parser_error = excluded.parser_error, parser_version = excluded.parser_version,
                    policy_version = excluded.policy_version, source_cap = excluded.source_cap,
                    updated_at = CURRENT_TIMESTAMP
            """, (harness, str(path), stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_dev,
                  stat_result.st_ino, stat_result.st_ctime_ns, detail, parser_version, policy_version, source_cap))
        self._write(record)

    def record_partial(self, harness: str, path: Path, stat_result, detail: str,
                       parser_version: str, policy_version: str, source_cap: Optional[int]) -> None:
        """Keep a prior complete snapshot when a changed source has no safe rows to replace it."""
        detail = detail.splitlines()[0][:500]
        def record(conn):
            conn.execute("""
                INSERT INTO source_files(harness, path, size, mtime_ns, device, inode, ctime_ns,
                    source_status, parser_error, parser_version, policy_version, source_cap)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'partial', ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET harness = excluded.harness, size = excluded.size,
                    mtime_ns = excluded.mtime_ns, device = excluded.device, inode = excluded.inode,
                    ctime_ns = excluded.ctime_ns, source_status = 'partial',
                    parser_error = excluded.parser_error, parser_version = excluded.parser_version,
                    policy_version = excluded.policy_version, source_cap = excluded.source_cap,
                    updated_at = CURRENT_TIMESTAMP
            """, (harness, str(path), stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_dev,
                  stat_result.st_ino, stat_result.st_ctime_ns, detail, parser_version, policy_version, source_cap))
        self._write(record)

    def record_pending(self, harness: str, path: Path, stat_result, detail: str,
                       parser_version: str, policy_version: str, source_cap: Optional[int]) -> None:
        """Record a torn active source without discarding a prior safe snapshot."""
        detail = detail.splitlines()[0][:500]
        def record(conn):
            conn.execute("""
                INSERT INTO source_files(harness, path, size, mtime_ns, device, inode, ctime_ns,
                    source_status, parser_error, parser_version, policy_version, source_cap)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET harness = excluded.harness, size = excluded.size,
                    mtime_ns = excluded.mtime_ns, device = excluded.device, inode = excluded.inode,
                    ctime_ns = excluded.ctime_ns, source_status = 'pending',
                    parser_error = excluded.parser_error, parser_version = excluded.parser_version,
                    policy_version = excluded.policy_version, source_cap = excluded.source_cap,
                    updated_at = CURRENT_TIMESTAMP
            """, (harness, str(path), stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_dev,
                  stat_result.st_ino, stat_result.st_ctime_ns, detail, parser_version, policy_version, source_cap))
        self._write(record)

    def record_live(self, harness: str, path: Path, stat_result, detail: str) -> None:
        """Record append activity without replacing a snapshot from an unstable source."""
        detail = detail.splitlines()[0][:500]
        def record(conn):
            conn.execute("""
                INSERT INTO source_files(harness, path, size, mtime_ns, device, inode, ctime_ns,
                    source_status, parser_error, parser_version, policy_version, source_cap)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'live', ?, '', '', NULL)
                ON CONFLICT(path) DO UPDATE SET harness = excluded.harness, size = excluded.size,
                    mtime_ns = excluded.mtime_ns, device = excluded.device, inode = excluded.inode,
                    ctime_ns = excluded.ctime_ns, source_status = 'live', parser_error = excluded.parser_error,
                    parser_version = '', policy_version = '', source_cap = NULL, updated_at = CURRENT_TIMESTAMP
            """, (harness, str(path), stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_dev,
                  stat_result.st_ino, stat_result.st_ctime_ns, detail))
        self._write(record)

    def record_access_failure(self, harness: str, path: Path, error: Exception) -> None:
        """Keep an inaccessible discovered path from being mislabeled as disappeared."""
        detail = (str(error).splitlines() or [type(error).__name__])[0][:500]
        def record(conn):
            existing = conn.execute("SELECT id FROM source_files WHERE path = ?", (str(path),)).fetchone()
            if existing:
                conn.execute("""
                    UPDATE source_files SET harness = ?, source_status = 'corrupt', parser_error = ?,
                        parser_version = '', policy_version = '', source_cap = NULL,
                        updated_at = CURRENT_TIMESTAMP WHERE id = ?
                """, (harness, detail, existing["id"]))
            else:
                conn.execute("""
                    INSERT INTO source_files(harness, path, size, mtime_ns, source_status, parser_error)
                    VALUES (?, ?, 0, 0, 'corrupt', ?)
                """, (harness, str(path), detail))
        self._write(record)

    def record_oversized(self, harness: str, path: Path, stat_result, limit: int,
                         parser_version: str = "", policy_version: str = "") -> None:
        """Record an honest partial-sync state without deleting an older snapshot."""
        detail = f"oversized source: {stat_result.st_size} bytes exceeds full-parser cap {limit} bytes"
        def record(conn):
            conn.execute("""
                INSERT INTO source_files(harness, path, size, mtime_ns, device, inode, ctime_ns,
                    source_status, parser_error, parser_version, policy_version, source_cap)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'oversized', ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET harness = excluded.harness, size = excluded.size,
                    mtime_ns = excluded.mtime_ns, device = excluded.device, inode = excluded.inode,
                    ctime_ns = excluded.ctime_ns, source_status = 'oversized',
                    parser_error = excluded.parser_error, parser_version = excluded.parser_version,
                    policy_version = excluded.policy_version, source_cap = excluded.source_cap,
                    updated_at = CURRENT_TIMESTAMP
            """, (harness, str(path), stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_dev,
                  stat_result.st_ino, stat_result.st_ctime_ns, detail, parser_version, policy_version, limit))
        self._write(record)

    def mark_missing_except(self, seen_paths: Iterable[str]) -> int:
        seen = tuple(seen_paths)
        def mark(conn):
            if seen:
                placeholders = ",".join("?" for _ in seen)
                cursor = conn.execute(
                    f"UPDATE source_files SET source_status = 'missing', updated_at = CURRENT_TIMESTAMP "
                    f"WHERE source_status != 'missing' AND path NOT IN ({placeholders})", seen)
            else:
                cursor = conn.execute(
                    "UPDATE source_files SET source_status = 'missing', updated_at = CURRENT_TIMESTAMP "
                    "WHERE source_status != 'missing'"
                )
            return cursor.rowcount
        return self._write(mark)

    def unknown_format_sources(self) -> int:
        return self._connect().execute(
            "SELECT COUNT(*) FROM source_files WHERE source_status = 'partial' AND parser_error LIKE ?",
            (UNKNOWN_FORMAT + "%",)).fetchone()[0]

    def status(self) -> dict:
        conn = self._connect()
        status_counts = {row["source_status"]: row["count"] for row in conn.execute(
            "SELECT source_status, COUNT(*) AS count FROM source_files GROUP BY source_status"
        )}
        messages = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        failures = conn.execute("SELECT COUNT(*) FROM source_files WHERE source_status = 'corrupt'").fetchone()[0]
        partial = conn.execute("SELECT COUNT(*) FROM source_files WHERE source_status = 'partial'").fetchone()[0]
        skipped = conn.execute("SELECT COUNT(*) FROM source_files WHERE source_status = 'skipped'").fetchone()[0]
        pending = conn.execute("SELECT COUNT(*) FROM source_files WHERE source_status = 'pending'").fetchone()[0]
        live = conn.execute("SELECT COUNT(*) FROM source_files WHERE source_status = 'live'").fetchone()[0]
        oversized = conn.execute("SELECT COUNT(*) FROM source_files WHERE source_status = 'oversized'").fetchone()[0]
        return {"schema_version": SCHEMA_VERSION, "data_dir": str(self.data_dir), "database": str(self.db_path),
                "sources": status_counts, "messages": messages, "parser_failures": failures,
                "partial_sources": partial, "skipped_sources": skipped, "pending_sources": pending,
                "live_sources": live,
                "oversized_sources": oversized}

    def known_source_paths(self) -> set[str]:
        """Every path this ledger has ever recorded, of any status — for a staleness diff."""
        conn = self._connect()
        return {row["path"] for row in conn.execute("SELECT path FROM source_files")}

    def known_source_stats(self) -> dict[str, tuple]:
        """Previously observed metadata and status for the staleness diagnostic only."""
        return {row["path"]: (row["size"], row["mtime_ns"], row["device"], row["inode"],
                              row["ctime_ns"], row["source_status"])
                for row in self._connect().execute(
                    "SELECT path, size, mtime_ns, device, inode, ctime_ns, source_status FROM source_files")}

    @staticmethod
    def _fts_query(query: str) -> Optional[str]:
        # FTS syntax is deliberately not exposed in V1: only Unicode word terms become
        # quoted literals, so punctuation and operators cannot alter the SQL/FTS program.
        terms = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
        return " AND ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms) or None

    @contextmanager
    def snapshot(self):
        """Several queries that must agree: a sync may replace rows, and reuse their ids, between them."""
        conn = self._connect()
        conn.execute("BEGIN")
        try:
            yield self
        finally:
            conn.rollback()

    def marks_since(self) -> Optional[str]:
        return LedgerReader(self._connect()).marks_since()

    def matching_user_messages(self, query: str, since: Optional[str] = None) -> Iterable[sqlite3.Row]:
        """Every user message that matches, best first; the caller decides who sent it.

        Held texts are few and have no text index.  They come last, with a negative id.
        """
        fts_query, terms = self._fts_query(query), search_terms(query)
        if not fts_query:
            return
        yield from self._connect().execute("""
                SELECT m.id, m.text, m.message_ts, m.channel, s.project
                FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid
                JOIN source_files s ON s.id = m.source_id
                WHERE messages_fts MATCH ? AND m.role = 'user' AND (? IS NULL OR m.message_ts >= ?)
                ORDER BY bm25(messages_fts) ASC, m.message_ts DESC, m.id DESC
        """, (fts_query, since, since))
        for row in self._connect().execute(
                "SELECT -h.id AS id, h.text, h.message_ts, h.channel, s.project FROM held_user_texts h "
                "JOIN source_files s ON s.id = h.source_id "
                "WHERE ? IS NULL OR h.message_ts >= ? ORDER BY h.message_ts DESC, h.id DESC", (since, since)):
            if terms <= search_terms(row["text"]):
                yield row

    def message_details(self, message_ids: list[int], context: int) -> list[dict]:
        """The same fields as ``search`` for known messages, in the given order."""
        conn, out = self._connect(), []
        for message_id in message_ids:
            table = ("messages" if message_id > 0 else
                     "(SELECT -id AS id, source_id, ordinal, 'user' AS role, text, message_ts FROM held_user_texts)")
            row = conn.execute(f"""
                    SELECT m.id, m.source_id, m.ordinal, m.role, m.text, m.message_ts,
                           s.harness, s.path, s.session_id, s.project, s.source_status
                    FROM {table} m JOIN source_files s ON s.id = m.source_id WHERE m.id = ?
            """, (message_id,)).fetchone()
            out.append(self._result(conn, row, max(0, min(context, 5))))
        return out

    @staticmethod
    def _result(conn: sqlite3.Connection, row: sqlite3.Row, context: int) -> dict:
        nearby = conn.execute("""
                SELECT role, text, message_ts FROM messages
                WHERE source_id = ? AND ordinal BETWEEN ? AND ? ORDER BY ordinal
        """, (row["source_id"], row["ordinal"] - context, row["ordinal"] + context)).fetchall()
        return {"message_id": row["id"], "harness": row["harness"], "session_id": row["session_id"],
                "project": row["project"], "path": row["path"], "role": row["role"],
                "text": row["text"], "timestamp": row["message_ts"],
                "source_status": row["source_status"], "completeness": _completeness(row["source_status"]),
                "content_basis": "snapshot",
                "context": [dict(item) for item in nearby]}

    def find(self, question: str, limit: int = 5, since: Optional[str] = None,
             before: Optional[str] = None) -> list[dict]:
        """The conversations that best fit a question, each once.

        No single message has to hold every word.  A conversation is as good as its best messages
        together, so one that stays on the subject beats one that mentions it in passing.
        """
        fts_query = question_query(question)
        if not fts_query:
            return []
        with self.snapshot():
            return self._find(self._connect(), fts_query, max(1, min(limit, 100)), since, before)

    @staticmethod
    def _find(conn: sqlite3.Connection, fts_query: str, limit: int, since: Optional[str],
              before: Optional[str]) -> list[dict]:
        rows = conn.execute("""
                SELECT m.id, m.role, m.message_ts, substr(m.text, 1, 400) AS opening, s.harness, s.session_id,
                       s.project, s.path, s.source_status, -bm25(messages_fts) AS relevance
                FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid
                JOIN source_files s ON s.id = m.source_id
                WHERE messages_fts MATCH ? AND (? IS NULL OR m.message_ts >= ?) AND (? IS NULL OR m.message_ts < ?)
                ORDER BY relevance DESC, m.message_ts DESC, m.id DESC LIMIT ?
        """, (fts_query, since, since, before, before, FIND_MESSAGES)).fetchall()
        hits: dict[tuple, dict] = {}      # conversation -> {opening of a message: its row}, best first
        for row in rows:
            hits.setdefault((row["harness"], row["session_id"]), {}).setdefault(row["opening"], row)

        def score(messages: dict) -> float:
            best = list(messages.values())[:FIND_PER_CONVERSATION]
            return sum(row["relevance"] * FIND_DECAY ** place for place, row in enumerate(best))

        found: list[dict] = []
        for (harness, session_id), messages in sorted(hits.items(), key=lambda item: -score(item[1])):
            # A resumed session can be a new file that repeats the old one: show it as a copy.
            original = next((f for f in found if 2 * len(f["openings"] & messages.keys()) >= len(messages)
                             and next(iter(messages)) in f["openings"]), None)
            if original:
                original["copies"].append(session_id)
            elif len(found) < limit:
                found.append({"harness": harness, "session_id": session_id, "copies": [],
                              "openings": messages.keys(), "best": next(iter(messages.values())),
                              "score": round(score(messages), 2)})
        results = []
        for item in found:
            best, openings = item.pop("best"), item.pop("openings")
            excerpt = conn.execute("SELECT snippet(messages_fts, 0, '', '', '…', 32) FROM messages_fts "
                                   "WHERE messages_fts MATCH ? AND rowid = ?", (fts_query, best["id"])).fetchone()[0]
            results.append({**item, "matching_messages": len(openings), "project": best["project"],
                            "path": best["path"], "source_status": best["source_status"], "message_id": best["id"],
                            "role": best["role"], "timestamp": best["message_ts"], "excerpt": excerpt})
        return results

    def search(self, query: str, limit: int = 20, context: int = 1, since: Optional[str] = None) -> list[dict]:
        fts_query = self._fts_query(query)
        if not fts_query:
            return []
        limit = max(1, min(limit, 100))
        context = max(0, min(context, 5))
        conn = self._connect()
        rows = conn.execute("""
                SELECT m.id, m.source_id, m.ordinal, m.role, m.text, m.message_ts,
                       s.harness, s.path, s.session_id, s.project, s.source_status,
                       bm25(messages_fts) AS relevance
                FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid
                JOIN source_files s ON s.id = m.source_id
                WHERE messages_fts MATCH ? AND (? IS NULL OR m.message_ts >= ?)
                ORDER BY relevance ASC, m.message_ts DESC, m.id DESC LIMIT ?
        """, (fts_query, since, since, limit)).fetchall()
        results = []
        for row in rows:
            nearby = conn.execute("""
                    SELECT role, text, message_ts FROM messages
                    WHERE source_id = ? AND ordinal BETWEEN ? AND ? ORDER BY ordinal
            """, (row["source_id"], row["ordinal"] - context, row["ordinal"] + context)).fetchall()
            results.append({
                    "message_id": row["id"], "harness": row["harness"], "session_id": row["session_id"],
                    "project": row["project"], "path": row["path"], "role": row["role"],
                    "text": row["text"], "timestamp": row["message_ts"], "relevance": row["relevance"],
                    "source_status": row["source_status"], "completeness": _completeness(row["source_status"]),
                    "content_basis": "snapshot",
                    "context": [dict(item) for item in nearby],
            })
        return results
