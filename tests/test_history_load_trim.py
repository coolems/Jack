"""Task 13 (L1): history is loaded + trimmed ONCE per turn, in O(n), from a bounded tail.

Before: the WebSocket handler called ``load_conversation_history`` (which already trims) and
then trimmed the result AGAIN on the event loop; ``trim_history_to_token_limit`` re-summed
the whole list for every dropped message (O(n^2)); and the loader SELECTed the entire
conversation with no LIMIT on every turn.

Now: the loader reads newest-first in LIMIT batches, stops at the first message that does
not fit the budget (same longest-suffix selection), and the handler does not trim again.
"""

import inspect
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

from _client_imports import client_import_root

with client_import_root():
    import utils.history_manager as hm
    from utils.history_manager import (
        estimate_message_tokens,
        load_conversation_history,
        trim_history_to_token_limit,
    )

REPO = Path(__file__).resolve().parents[1]
CLIENT = REPO / "CLIENT"


def _reference_trim(messages, max_tokens, reserve=hm.SYSTEM_PROMPT_TOKENS_ESTIMATE):
    """The old naive algorithm: pop oldest until the sum fits."""
    budget = max_tokens - reserve
    if budget <= 0:
        budget = max_tokens
    trimmed = list(messages)
    while sum(estimate_message_tokens(m) for m in trimmed) > budget:
        trimmed.pop(0)
    return trimmed


class TrimComplexityTests(unittest.TestCase):
    def test_trim_matches_reference_for_random_histories(self):
        rng = random.Random(20261215)
        for _ in range(40):
            n = rng.randint(0, 40)
            msgs = [
                {"role": "user" if i % 3 == 0 else "assistant",
                 "content": "x" * rng.randint(1, 800)}
                for i in range(n)
            ]
            max_tokens = rng.randint(50, 2000)
            got = trim_history_to_token_limit(msgs, max_tokens=max_tokens)
            want = _reference_trim(msgs, max_tokens)
            self.assertEqual([m["content"] for m in got], [m["content"] for m in want])
            self.assertLessEqual(sum(estimate_message_tokens(m) for m in got),
                                 max(max_tokens - hm.SYSTEM_PROMPT_TOKENS_ESTIMATE, max_tokens))

    def test_trim_estimates_each_message_once(self):
        """A linear scan: n estimates, not the n + (n-1) + ... of the old pop/sum loop."""
        calls = {"n": 0}
        real = hm.estimate_message_tokens

        def counting(msg):
            calls["n"] += 1
            return real(msg)

        msgs = [{"role": "user", "content": "y" * 40 + str(i)} for i in range(60)]
        old = hm.estimate_message_tokens
        hm.estimate_message_tokens = counting
        try:
            got = trim_history_to_token_limit(msgs, max_tokens=200)
        finally:
            hm.estimate_message_tokens = old
        self.assertLess(len(got), len(msgs))
        self.assertEqual(calls["n"], len(msgs), "one pass over the list")

    def test_source_has_no_quadratic_pop_loop(self):
        src = inspect.getsource(trim_history_to_token_limit)
        self.assertNotIn("pop(0)", src)
        self.assertNotIn("while sum(", src)


# ---------------------------------------------------------------------------
# Bounded newest-first loader against a real SQLite file
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT,
    role TEXT,
    content TEXT,
    media_urls TEXT,
    file_contents TEXT,
    is_steer INTEGER DEFAULT 0,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""


class _CursorProxy:
    def __init__(self, cur, stats):
        self._cur = cur
        self._stats = stats

    def execute(self, sql, params=()):
        self._stats["queries"].append(sql)
        self._cur.execute(sql, params)
        return self

    def fetchall(self):
        rows = self._cur.fetchall()
        self._stats["rows"] += len(rows)
        return rows


class _ConnProxy:
    def __init__(self, conn, stats):
        self._conn = conn
        self._stats = stats

    def cursor(self):
        return _CursorProxy(self._conn.cursor(), self._stats)

    def close(self):
        self._conn.close()


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "h.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()
        self._orig_factory = hm.get_db_connection

    def tearDown(self):
        hm.get_db_connection = self._orig_factory
        self.tmp.cleanup()

    def _insert(self, rows):
        """rows: list of (role, content, media_urls, file_contents, timestamp)."""
        conn = sqlite3.connect(self.db_path)
        for i, (role, content, media, files, ts) in enumerate(rows):
            conn.execute(
                "INSERT INTO messages (id, conversation_id, role, content, media_urls, "
                "file_contents, timestamp) VALUES (?, 'c1', ?, ?, ?, ?, ?)",
                (f"m{i}", role, content, media, files, ts),
            )
        conn.commit()
        conn.close()

    def _patch_conn(self):
        stats = {"queries": [], "rows": 0}

        def factory():
            conn = _ConnProxy(sqlite3.connect(self.db_path), stats)
            return conn

        hm.get_db_connection = factory
        return stats

    def _load_all_chronological(self):
        conn = sqlite3.connect(self.db_path)
        cur = conn.execute(
            "SELECT rowid, timestamp, role, content, media_urls, file_contents "
            "FROM messages WHERE conversation_id = 'c1' ORDER BY timestamp, rowid"
        )
        rows = cur.fetchall()
        conn.close()
        out = []
        for _rowid, _ts, role, content, media, files in rows:
            msg = hm._row_to_history_message((role, content, media, files), "c1")
            if msg is not None:
                out.append(msg)
        return out

    def _rows(self, n):
        rows = []
        for i in range(n):
            ts = f"2026-01-01 00:00:{i // 60:02d}"
            if i % 7 == 0:
                rows.append(("user", f"question {i} " + "q" * 40, None, None, ts))
            else:
                rows.append(("assistant", f"answer {i} " + "a" * 80, None, None, ts))
        return rows

    def test_returns_the_same_suffix_as_full_load_then_trim(self):
        self._insert(self._rows(260))
        self._patch_conn()
        reference = self._load_all_chronological()
        for max_tokens in (600, 1500, 4000, 100000):
            got = load_conversation_history("c1", max_tokens=max_tokens)
            want = _reference_trim(reference, max_tokens)
            self.assertEqual([m["content"] for m in got], [m["content"] for m in want],
                             f"max_tokens={max_tokens}")

    def test_oldest_first_order_and_rowid_tiebreak(self):
        same_ts = "2026-01-01 00:00:00"
        self._insert([
            ("user", "first", None, None, same_ts),
            ("assistant", "second", None, None, same_ts),
            ("user", "third", None, None, "2026-01-01 00:00:01"),
        ])
        self._patch_conn()
        got = load_conversation_history("c1", max_tokens=100000)
        self.assertEqual([m["content"] for m in got], ["first", "second", "third"])

    def test_reads_only_the_newest_batches_not_the_whole_transcript(self):
        self._insert(self._rows(600))
        stats = self._patch_conn()
        orig_batch = hm.HISTORY_LOAD_BATCH_ROWS
        hm.HISTORY_LOAD_BATCH_ROWS = 25
        try:
            got = load_conversation_history("c1", max_tokens=600)
        finally:
            hm.HISTORY_LOAD_BATCH_ROWS = orig_batch
        self.assertGreater(len(got), 0)
        self.assertLess(stats["rows"], 100, "stopped near the budget, did not read 600 rows")
        self.assertGreaterEqual(len(stats["queries"]), 1)
        for sql in stats["queries"]:
            self.assertIn("LIMIT ?", sql)
            self.assertIn("ORDER BY timestamp DESC, rowid DESC", sql)

    def test_budget_smaller_than_newest_message_stops_after_one_batch(self):
        self._insert(self._rows(150))
        stats = self._patch_conn()
        got = load_conversation_history("c1", max_tokens=10)  # reserve leaves budget <= 0
        self.assertEqual(got, [])
        self.assertEqual(len(stats["queries"]), 1, "no second batch after the budget was hit")
        self.assertEqual(stats["rows"], hm.HISTORY_LOAD_BATCH_ROWS)

    def test_keyset_pagination_covers_all_batches(self):
        self._insert(self._rows(70))
        self._patch_conn()
        orig_batch = hm.HISTORY_LOAD_BATCH_ROWS
        hm.HISTORY_LOAD_BATCH_ROWS = 20
        try:
            got = load_conversation_history("c1", max_tokens=10_000_000)
        finally:
            hm.HISTORY_LOAD_BATCH_ROWS = orig_batch
        self.assertEqual(len(got), 70, "all pages walked")
        self.assertEqual(got[0]["content"].split()[1], "0")
        self.assertEqual(got[-1]["content"].split()[1], "69")

    def test_empty_assistant_rows_are_dropped_and_metadata_reattached(self):
        self._insert([
            ("user", "hello", None, None, "2026-01-01 00:00:00"),
            ("assistant", "   ", None, None, "2026-01-01 00:00:01"),
            ("assistant", "with picture", '["C:/x/a.png"]', None, "2026-01-01 00:00:02"),
            ("assistant", "with file", None, '{"data.txt": "abc"}', "2026-01-01 00:00:03"),
        ])
        self._patch_conn()
        got = load_conversation_history("c1", max_tokens=100000)
        self.assertEqual([m["content"] for m in got],
                         ["hello", "with picture", "with file"])
        self.assertEqual(got[1].get("_image_paths"), ["C:/x/a.png"])
        self.assertEqual(got[2].get("_file_contents"), {"data.txt": "abc"})

    def test_base64_in_content_is_sanitized_unless_images_included(self):
        big = "'image_base64': '" + "A" * 20000 + "'"
        self._insert([("user", big, None, None, "2026-01-01 00:00:00")])
        self._patch_conn()
        clean = load_conversation_history("c1", max_tokens=100000)
        self.assertLess(len(clean[0]["content"]), 2000)
        self.assertIn("[image:", clean[0]["content"])
        raw = load_conversation_history("c1", max_tokens=100000, include_images=True)
        self.assertEqual(len(raw[0]["content"]), len(big))


class WiringTests(unittest.TestCase):
    def test_handler_loads_and_trims_once(self):
        src = (CLIENT / "app" / "websocket" / "handler.py").read_text(encoding="utf-8")
        self.assertNotIn("trim_history_to_token_limit", src,
                         "the loader already trims; no second on-loop trim")
        # one import alias + ONE call site
        self.assertEqual(src.count('ctx["history"] = await asyncio.to_thread'), 1)
        self.assertEqual(src.count("load_history_from_db") - 1, 1)
        self.assertIn("max_tokens=max_history_tokens()", src)

    def test_loader_has_single_trim_pass(self):
        src = inspect.getsource(load_conversation_history)
        self.assertIn("LIMIT ?", src)
        self.assertNotIn("trim_history_to_token_limit(", src)

    def test_database_adds_composite_index(self):
        src = (CLIENT / "app" / "database.py").read_text(encoding="utf-8")
        self.assertIn("idx_messages_conversation_ts", src)
        self.assertIn("ON messages(conversation_id, timestamp)", src)


if __name__ == "__main__":
    unittest.main()
