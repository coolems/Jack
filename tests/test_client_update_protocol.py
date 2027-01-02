"""Phase 3 - SERVER side of the CLIENT update stream (app/client_dist/update_session.py).

One UpdateSession per connection: begin snapshots the SERVER-owned file list + hash,
each next streams exactly one file frame (utf-8 text or base64 binary), and the request
for seq total+1 answers complete. Out-of-order or unknown requests get an error frame.
"""
import base64
import json
import tempfile
import unittest
from pathlib import Path

from app.client_dist import update_session, version


def _write(root: Path, rel: str, data) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        p.write_bytes(data)
    else:
        p.write_text(data, encoding="utf-8", newline="\n")


class UpdateSessionTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        _write(self.root, "app/a.py", "print('a')\n")
        _write(self.root, "static/b.js", "console.log(1);\n")
        _write(self.root, "tools/blob.bin", b"\x00\xff\xfe\x80binary")
        # user/runtime data is never part of the stream
        _write(self.root, "settings.json", "{}")
        _write(self.root, "chat_history.db", "db")
        version.set_client_dir(str(self.root))
        self.final = version.refresh_client_version(str(self.root))

    def tearDown(self):
        version.reset_for_tests()
        self._td.cleanup()

    def test_begin_snapshots_the_owned_files(self):
        s = update_session.UpdateSession()
        frame = s.begin()
        self.assertEqual(frame["type"], "client_update_started")
        self.assertEqual(frame["final_hash"], self.final)
        self.assertEqual(frame["total_files"], 3)
        self.assertEqual(s.files, ["app/a.py", "static/b.js", "tools/blob.bin"])
        self.assertGreater(frame["total_bytes"], 0)

    def test_started_frame_carries_the_keep_spec(self):
        s = update_session.UpdateSession()
        frame = s.begin()
        self.assertEqual(frame["keep"], version.keep_spec())
        self.assertIn("client_updater", frame["keep"]["dirs"])
        self.assertIn("webview_data", frame["keep"]["dirs"])
        self.assertIn("settings.json", frame["keep"]["names"])
        self.assertIn(".db", frame["keep"]["suffixes"])

    def test_stream_one_file_per_next_in_order(self):
        s = update_session.UpdateSession()
        s.begin()
        f1 = s.next(1)
        self.assertEqual((f1["type"], f1["seq"], f1["total"]), ("client_update_file", 1, 3))
        self.assertEqual(f1["path"], "app/a.py")
        self.assertEqual(f1["encoding"], "utf-8")
        self.assertEqual(f1["content"], "print('a')\n")
        f2 = s.next(2)
        self.assertEqual(f2["path"], "static/b.js")
        # binary file arrives as base64
        f3 = s.next(3)
        self.assertEqual(f3["path"], "tools/blob.bin")
        self.assertEqual(f3["encoding"], "base64")
        self.assertEqual(base64.b64decode(f3["content"]), b"\x00\xff\xfe\x80binary")

    def test_file_frames_carry_size_and_sha256(self):
        import hashlib
        s = update_session.UpdateSession()
        s.begin()
        f1 = s.next(1)
        self.assertEqual(f1["size"], len("print('a')\n".encode("utf-8")))
        self.assertEqual(f1["sha256"], hashlib.sha256("print('a')\n".encode("utf-8")).hexdigest())
        # seq must be followed; fetch 2 then 3 and check the binary frame
        s.next(2)
        f3 = s.next(3)
        self.assertEqual(f3["size"], len(b"\x00\xff\xfe\x80binary"))
        self.assertEqual(f3["sha256"], hashlib.sha256(b"\x00\xff\xfe\x80binary").hexdigest())

    def test_begin_refuses_oversized_file(self):
        _write(self.root, "big.bin", b"x" * (update_session.MAX_FILE_BYTES + 1))
        version.refresh_client_version(str(self.root))
        s = update_session.UpdateSession()
        frame = s.begin()
        self.assertEqual(frame["type"], "client_update_error")
        self.assertIn("too large", frame["message"])
        self.assertFalse(s.active)

    def test_complete_only_after_the_last_file(self):
        s = update_session.UpdateSession()
        s.begin()
        s.next(1)
        early = s.next(3)                       # skipped file 2 -> out of order, not complete
        self.assertEqual(early["type"], "client_update_error")
        s.next(2)
        s.next(3)
        done = s.next(4)
        self.assertEqual(done, {"type": "client_update_complete",
                                "final_hash": self.final, "files_sent": 3})
        self.assertFalse(s.active)

    def test_next_before_begin_is_an_error(self):
        s = update_session.UpdateSession()
        self.assertEqual(s.next(1)["type"], "client_update_error")

    def test_bad_seq_is_an_error(self):
        s = update_session.UpdateSession()
        s.begin()
        self.assertEqual(s.next("x")["type"], "client_update_error")
        self.assertEqual(s.next(0)["type"], "client_update_error")

    def test_launcher_is_streamed_first(self):
        _write(self.root, "desktop.py", "# launcher\n")
        self.final = version.refresh_client_version(str(self.root))
        s = update_session.UpdateSession()
        frame = s.begin()
        self.assertEqual(frame["total_files"], 4)
        self.assertEqual(s.files[0], "desktop.py")
        self.assertEqual(s.next(1)["path"], "desktop.py")

    def test_missing_file_reports_error_frame(self):
        s = update_session.UpdateSession()
        s.begin()
        (self.root / "app/a.py").unlink()
        frame = s.next(1)
        self.assertEqual(frame["type"], "client_update_error")
        self.assertIn("app/a.py", frame["message"])

    def test_begin_refuses_missing_owned_file(self):
        # A file that vanished after hashing must fail at begin, not mid-pull.
        _write(self.root, "app/a.py", "print('a')\n")
        s = update_session.UpdateSession()
        (self.root / "app/a.py").unlink()
        frame = s.begin()
        self.assertEqual(frame["type"], "client_update_error")
        self.assertIn("missing", frame["message"])
        self.assertFalse(s.active)

    def test_max_file_bytes_fits_base64_in_the_ws_cap(self):
        # base64 inflates by 4/3; the largest allowed raw file must still fit
        # the 10 MiB WS frame cap with room for the JSON envelope.
        import math
        self.assertLess(math.ceil(update_session.MAX_FILE_BYTES * 4 / 3) + 4096, 10485760)

    def test_file_frames_are_json_serialisable(self):
        s = update_session.UpdateSession()
        s.begin()
        frame = s.next(1)
        self.assertEqual(json.loads(json.dumps(frame))["path"], "app/a.py")


class UpdateFrameTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        _write(self.root, "app/a.py", "A")
        version.set_client_dir(str(self.root))
        self.final = version.refresh_client_version(str(self.root))

    def tearDown(self):
        version.reset_for_tests()
        self._td.cleanup()

    def test_full_cycle_through_update_frame(self):
        session = None
        session, frame = update_session.update_frame(session, {"type": "client_update_begin"})
        self.assertIsNotNone(session)
        self.assertEqual(frame["type"], "client_update_started")
        session, frame = update_session.update_frame(session, {"type": "client_update_next", "seq": 1})
        self.assertEqual(frame["path"], "app/a.py")
        session, frame = update_session.update_frame(session, {"type": "client_update_next", "seq": 2})
        self.assertEqual(frame["type"], "client_update_complete")
        self.assertIsNone(session)              # finished session is dropped

    def test_next_without_begin_returns_error(self):
        session, frame = update_session.update_frame(None, {"type": "client_update_next", "seq": 1})
        self.assertIsNone(session)
        self.assertEqual(frame["type"], "client_update_error")

    def test_server_wiring(self):
        repo = Path(__file__).resolve().parents[1]
        ws_loop = (repo / "app/providers/coolems/direct_ws/ws_loop.py").read_text(encoding="utf-8")
        self.assertIn('t in ("client_update_begin", "client_update_next")', ws_loop)
        self.assertIn("update_frame(update_session, msg)", ws_loop)
        self.assertIn("update_session = None", ws_loop)
        relay = (repo / "app/providers/coolems/ws_brain_relay/connection.py").read_text(encoding="utf-8")
        self.assertIn('msg_type in ("client_update_begin", "client_update_next")', relay)
        self.assertIn("_relay_update_sessions.pop(_gone_client, None)", relay)


if __name__ == "__main__":
    unittest.main()
