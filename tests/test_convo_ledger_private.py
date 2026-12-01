import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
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
            with patch.object(Path, "chmod", side_effect=PermissionError("fixture")):
                with self.assertRaisesRegex(PermissionError, "ledger"):
                    ledger._connect()
            self.assertFalse(ledger.db_path.exists())

    def test_failed_chmod_on_wide_database_prevents_migration(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp)) as ledger:
            ledger.db_path.touch()
            ledger.db_path.chmod(0o644)
            with patch.object(Path, "chmod", side_effect=PermissionError("fixture")):
                with self.assertRaisesRegex(PermissionError, "ledger.sqlite3"):
                    ledger._connect()
            with sqlite3.connect(ledger.db_path) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)

    def test_existing_private_modes_allow_operation(self):
        with tempfile.TemporaryDirectory() as tmp, LEDGER.Ledger(Path(tmp)) as ledger:
            ledger.data_dir.chmod(0o700)
            ledger.db_path.touch(mode=0o600)
            ledger.db_path.chmod(0o600)
            with patch.object(Path, "chmod", side_effect=PermissionError("fixture")):
                self.assertEqual(
                    ledger._connect().execute("PRAGMA user_version").fetchone()[0],
                    LEDGER.SCHEMA_VERSION,
                )
