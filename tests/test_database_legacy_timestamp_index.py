"""init_db must not fail on a legacy messages table that has no timestamp column.

The composite index idx_messages_conversation_ts (history loader's ORDER BY timestamp
DESC, rowid DESC) is created on every init. An old/legacy messages table without a
timestamp column has nothing to order by - creating the index there raised
OperationalError('no such column: timestamp') and aborted the whole migration
(workspace_note / unread_finished / parent_id never got added).
"""

import importlib.util
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATABASE_PY = ROOT / "CLIENT" / "app" / "database.py"
_STUBBED = ("client_config", "app.db_manager", "app.workspace_tree")


class LegacyTimestampIndexTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: sys.modules.get(k) for k in _STUBBED}
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "legacy.db"
        stubs = {name: types.ModuleType(name) for name in _STUBBED}
        stubs["client_config"].MODEL_NAME = "test-model"
        stubs["app.db_manager"].init_db_manager = lambda path: None
        stubs["app.db_manager"].get_db_connection = lambda: sqlite3.connect(self.db_path)
        stubs["app.db_manager"].close_db_connection = lambda conn: conn.close()
        stubs["app.workspace_tree"].migrate_workspace_ids = lambda cursor: None
        sys.modules.update(stubs)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self._tmp.cleanup()

    def _load_database(self):
        spec = importlib.util.spec_from_file_location("_database_index_test", DATABASE_PY)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_legacy_messages_table_without_timestamp_still_migrates(self):
        legacy = sqlite3.connect(str(self.db_path))
        legacy.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT, ip_address TEXT)")
        legacy.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT)")
        legacy.commit()
        legacy.close()

        self._load_database().init_db(str(self.db_path))  # must not raise

        check = sqlite3.connect(str(self.db_path))
        try:
            cols = [r[1] for r in check.execute("PRAGMA table_info(conversations)")]
            self.assertIn("workspace_note", cols)
            indexes = [r[1] for r in check.execute("PRAGMA index_list(messages)")]
            self.assertNotIn("idx_messages_conversation_ts", indexes)
        finally:
            check.close()

    def test_fresh_database_gets_the_timestamp_index(self):
        self._load_database().init_db(str(self.db_path))

        check = sqlite3.connect(str(self.db_path))
        try:
            indexes = [r[1] for r in check.execute("PRAGMA index_list(messages)")]
            self.assertIn("idx_messages_conversation_ts", indexes)
        finally:
            check.close()


if __name__ == "__main__":
    unittest.main()
