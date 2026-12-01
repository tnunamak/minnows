import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "tools/convo/lib/convo_ledger.py"
SPEC = importlib.util.spec_from_file_location("_privacy_test_convo_ledger", SOURCE)
LEDGER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = LEDGER
SPEC.loader.exec_module(LEDGER)


class LedgerPrivacyTests(unittest.TestCase):
    def test_failed_chmod_on_wide_directory_prevents_connect(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp) / "ledger") as ledger:
            ledger.data_dir.mkdir()
            ledger.data_dir.chmod(0o755)
            with patch.object(LEDGER.os, "fchmod", side_effect=PermissionError("fixture")):
                with self.assertRaisesRegex(PermissionError, "ledger"):
                    ledger._connect()
            self.assertFalse(ledger.db_path.exists())

    def test_failed_chmod_on_wide_database_prevents_migration(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp)) as ledger:
            ledger.db_path.touch()
            ledger.db_path.chmod(0o644)
            with patch.object(LEDGER.os, "fchmod", side_effect=PermissionError("fixture")):
                with self.assertRaisesRegex(PermissionError, "ledger.sqlite3"):
                    ledger._connect()
            with sqlite3.connect(ledger.db_path) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)

    def test_existing_private_modes_allow_operation(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp)) as ledger:
            ledger.data_dir.chmod(0o700)
            ledger.db_path.touch(mode=0o600)
            ledger.db_path.chmod(0o600)
            with patch.object(LEDGER.os, "fchmod", side_effect=PermissionError("fixture")):
                self.assertEqual(
                    ledger._connect().execute("PRAGMA user_version").fetchone()[0],
                    LEDGER.SCHEMA_VERSION,
                )

    def test_symlink_directory_does_not_touch_its_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir(mode=0o755)
            link = Path(tmp) / "ledger"
            link.symlink_to(real, target_is_directory=True)
            with LEDGER.Ledger(link) as ledger:
                with self.assertRaisesRegex(PermissionError, "ledger"):
                    ledger.status()
                with self.assertRaisesRegex(PermissionError, "ledger"):
                    with ledger.sync_lock():
                        self.fail("unexpected sync lock for a symlink")
            self.assertEqual(real.stat().st_mode & 0o777, 0o755)
            self.assertEqual(list(real.iterdir()), [])

    def test_symlink_database_does_not_chmod_or_migrate_target(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp)) as ledger:
            target = Path(tmp) / "other.sqlite3"
            with sqlite3.connect(target):
                pass
            target.chmod(0o644)
            ledger.db_path.symlink_to(target)
            with self.assertRaisesRegex(PermissionError, "ledger.sqlite3"):
                ledger.status()
            self.assertEqual(target.stat().st_mode & 0o777, 0o644)
            with sqlite3.connect(target) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)

    def test_empty_access_error_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp)) as ledger:
            source = Path(tmp) / "missing.jsonl"
            ledger.record_access_failure("test", source, OSError())
            row = ledger._connect().execute("SELECT source_status, parser_error FROM source_files").fetchone()
            self.assertEqual(tuple(row), ("corrupt", "OSError"))

    def test_search_bounds_query_bytes_and_terms(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp)) as ledger:
            self.assertEqual(ledger.search("one short query"), [])
            with self.assertRaisesRegex(ValueError, "search query.*bytes"):
                ledger.search("é" * 3000)
            with self.assertRaisesRegex(ValueError, "search query.*terms"):
                ledger.search(" ".join(f"word{i}" for i in range(100)))

    def test_old_schema_can_be_opened_concurrently(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            with sqlite3.connect(data_dir / "ledger.sqlite3") as db:
                db.executescript("""
                    CREATE TABLE source_files (id INTEGER PRIMARY KEY, path TEXT);
                    INSERT INTO source_files (id, path) VALUES (1, 'old-source');
                    PRAGMA user_version = 1;
                """)
            first_at_alter = threading.Event()
            second_reached_migration = threading.Event()
            worker = threading.local()
            connect = sqlite3.connect
            flock = LEDGER.fcntl.flock

            def signal_lock_attempt(fd, operation):
                if worker.name == "second" and operation == LEDGER.fcntl.LOCK_EX:
                    second_reached_migration.set()
                flock(fd, operation)

            class SlowMigration(sqlite3.Connection):
                def execute(self, sql, *args):
                    if worker.name == "first" and sql.startswith("ALTER TABLE") and not first_at_alter.is_set():
                        first_at_alter.set()
                        if not second_reached_migration.wait(5):
                            raise RuntimeError("second open did not enter migration")
                    cursor = super().execute(sql, *args)
                    if worker.name == "second" and sql.startswith("PRAGMA user_version ="):
                        second_reached_migration.set()
                    return cursor

            def open_version(name):
                worker.name = name
                with LEDGER.Ledger(data_dir) as ledger:
                    conn = ledger._connect()
                    return tuple(conn.execute("SELECT path FROM source_files").fetchone()), conn.execute("PRAGMA user_version").fetchone()[0]

            with (patch.object(sqlite3, "connect", side_effect=lambda *args, **kwargs: connect(*args, factory=SlowMigration, **kwargs)),
                  patch.object(LEDGER.fcntl, "flock", side_effect=signal_lock_attempt)):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(open_version, "first")
                    self.assertTrue(first_at_alter.wait(5))
                    second = pool.submit(open_version, "second")
                    expected = (("old-source",), LEDGER.SCHEMA_VERSION)
                    self.assertEqual(second.result(timeout=8), expected)
                    self.assertEqual(first.result(timeout=8), expected)

    def test_close_clears_ownership_and_closes_after_rollback_fails(self):
        ledger = LEDGER.Ledger(Path("unused"))
        closed = []

        class Handle:
            def rollback(self):
                raise RuntimeError("fixture rollback error")

            def close(self):
                closed.append(True)
                raise OSError("fixture secondary close error")

        ledger._conn = Handle()
        ledger._batch_active = True
        with self.assertRaisesRegex(RuntimeError, "rollback error"):
            ledger.close()
        self.assertEqual(closed, [True])
        self.assertIsNone(ledger._conn)
        self.assertFalse(ledger._batch_active)
        ledger.close()
