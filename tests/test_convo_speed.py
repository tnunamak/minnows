"""What keeps `convo` quick on a large history, counted in statements and bytes, not in seconds."""
import importlib.machinery
import importlib.util
import sqlite3
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
CONVO = REPO / "tools" / "convo" / "convo"


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def test_sync_adds_many_messages_with_each_statement(tmp_path, monkeypatch):
    """The index is written out once a statement, so a statement a message doubles a first sync."""
    ledger_lib = load("convo_ledger_speed", REPO / "tools" / "convo" / "lib" / "convo_ledger.py")
    monkeypatch.setenv("CONVO_DATA_DIR", str(tmp_path / "data"))
    messages = [ledger_lib.Message("user" if i % 2 == 0 else "assistant", f"invented message {i}", None)
                for i in range(400)]
    source = ledger_lib.ParsedSource("claude", str(tmp_path / "s.jsonl"), 1, 1, 1, 1, 1, "s", None, messages,
                                     "present", None)
    statements = []
    with ledger_lib.Ledger() as ledger:
        conn = ledger._connect()

        class Counted:
            def execute(self, sql, parameters=()):
                statements.append(sql)
                return conn.execute(sql, parameters)

            def executemany(self, sql, rows):
                rows = list(rows)
                statements.extend([sql] * len(rows))  # SQLite runs one statement for each row
                return conn.executemany(sql, rows)

        with conn:
            ledger_lib.Ledger._replace_source_rows(Counted(), source, "hash", "v", "v", None)
        stored = [tuple(row) for row in conn.execute("SELECT ordinal, role, text FROM messages ORDER BY id")]
        found = conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'invented'").fetchone()[0]

    assert stored == [(i, m.role, m.text) for i, m in enumerate(messages)]
    assert found == len(messages)
    assert sum("INTO messages(" in sql for sql in statements) <= 3
