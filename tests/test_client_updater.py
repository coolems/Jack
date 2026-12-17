"""Phase 3 - the frozen CLIENT updater (CLIENT/client_updater/).

Runs against a temporary CLIENT tree with a scripted fake server connection:
  - preserved config (settings.json, .api_client_keys.json) is read, never rewritten;
  - candidates: direct addresses first, relay only when its TLS is trusted (CA verify or pin);
  - wipe deletes every file the keep list from client_update_started does not keep
    (dirs/names/suffixes); a SERVER that sends no keep list falls back to wiping the
    paths listed in the legacy client_files.txt;
  - the stream pulls file by file into staging, writes desktop.py in place first,
    and on complete moves everything into place, writes the stamp and removes
    pending.json;
  - a server error keeps pending.json (next launch re-runs the full pull);
  - unsafe paths from the SERVER are refused.
"""
import base64
import json
import tempfile
import unittest
from pathlib import Path

from _client_imports import client_import_root

REPO = Path(__file__).resolve().parents[1]
CLIENT = REPO / "CLIENT"


def _write(root: Path, rel: str, data) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        p.write_bytes(data)
    else:
        p.write_text(data, encoding="utf-8")


KEEP_SPEC = {
    "dirs": ["venv", "__pycache__", ".temp", "logs", "certs", ".git", "node_modules",
             "client_updater", "runtimes", "webview_data"],
    "names": ["settings.json", ".api_client_keys.json", "addons.json", "mcp_servers.json",
              "search_engines.json", "client_version.txt", "pending.json", "client_files.txt"],
    "suffixes": [".db", ".pyc", ".log", ".tmp"],
}


class _FakeServerConn:
    """Scripted stand-in for the SERVER side of the update protocol."""

    def __init__(self, server_dir: Path, api_key: str = "SECRET", fail_at_seq: int = 0,
                 unsafe_path: str = "", keep=KEEP_SPEC):
        self.server_dir = server_dir
        self.api_key = api_key
        self.fail_at_seq = fail_at_seq
        self.unsafe_path = unsafe_path
        self.keep = keep
        self.sent = []
        self.out = []
        self.closed = False
        files = sorted(p.relative_to(server_dir).as_posix()
                       for p in server_dir.rglob("*") if p.is_file())
        # the SERVER streams the launcher first (same order as UpdateSession.begin)
        self.files = [f for f in files if f == "desktop.py"] + [f for f in files if f != "desktop.py"]
        self.sent_files = 0

    def _push(self, frame):
        self.out.append(json.dumps(frame))

    def send_text(self, text):
        msg = json.loads(text)
        self.sent.append(msg)
        t = msg["type"]
        if t == "auth":
            if msg.get("api_key") != self.api_key:
                self._push({"type": "error", "message": "bad key"})
            else:
                self._push({"type": "auth_ok", "role": "admin"})
        elif t == "client_update_begin":
            frame = {"type": "client_update_started", "final_hash": "H" * 64,
                     "total_files": len(self.files), "total_bytes": 1}
            if self.keep is not None:
                frame["keep"] = self.keep
            self._push(frame)
        elif t == "client_update_next":
            seq = msg["seq"]
            if seq == len(self.files) + 1:
                self._push({"type": "client_update_complete", "final_hash": "H" * 64,
                            "files_sent": self.sent_files})
                return
            if self.fail_at_seq and seq == self.fail_at_seq:
                self._push({"type": "client_update_error", "message": "boom"})
                return
            rel = self.unsafe_path if (self.unsafe_path and seq == 1) else self.files[seq - 1]
            data = b"evil" if (self.unsafe_path and seq == 1) else (self.server_dir / rel).read_bytes()
            try:
                enc, content = "utf-8", data.decode("utf-8")
            except UnicodeDecodeError:
                enc, content = "base64", base64.b64encode(data).decode("ascii")
            self.sent_files = seq
            self._push({"type": "client_update_file", "seq": seq, "total": len(self.files),
                        "path": rel, "encoding": enc, "content": content})

    def recv_text(self):
        return self.out.pop(0) if self.out else None

    def close(self):
        self.closed = True


class UpdaterTreeCase(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from client_updater import updater
        self.updater = updater
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name) / "CLIENT"
        self.root.mkdir()
        _write(self.root, "client_config/settings.json", json.dumps({"server_address": "10.0.0.5:8080"}))
        _write(self.root, "client_config/.api_client_keys.json",
               json.dumps([{"email": "a@b.c", "key": "SECRET"}]))
        _write(self.root, "pending.json", json.dumps({"server_hash": "old"}))
        _write(self.root, "client_version.txt", "OLD\n")
        _write(self.root, "app/old.py", "old")
        _write(self.root, "app/also_old.py", "old2")
        _write(self.root, "app/stray_old.py", "never listed anywhere")
        # preserved local data
        _write(self.root, "chat_history.db", "db")
        _write(self.root, ".temp/mine.txt", "mine")
        _write(self.root, "client_updater/frozen.py", "frozen")
        _write(self.root, "webview_data/EBWebView/Cookies", "cache")

        self.server = Path(self._td.name) / "SERVER"
        _write(self.server, "desktop.py", "# new launcher\n")
        _write(self.server, "app/old.py", "new content\n")
        _write(self.server, "app/new.py", "brand new\n")
        _write(self.server, "tools/blob.bin", b"\x00\x01\xffbinary")
        self.conn = _FakeServerConn(self.server)

    def tearDown(self):
        self._td.cleanup()
        self._scope.__exit__(None, None, None)

    def _run(self, conn=None):
        conn = conn or self.conn
        return self.updater.run_update(str(self.root), connect=lambda c, log: conn,
                                       log=lambda *a, **k: None)


class UpdateFlowTests(UpdaterTreeCase):
    def test_full_update_applies_files_and_writes_the_stamp(self):
        final = self._run()
        self.assertEqual(final, "H" * 64)
        self.assertEqual((self.root / "app/old.py").read_text(encoding="utf-8"), "new content\n")
        self.assertEqual((self.root / "app/new.py").read_text(encoding="utf-8"), "brand new\n")
        self.assertEqual((self.root / "desktop.py").read_text(encoding="utf-8"), "# new launcher\n")
        self.assertEqual((self.root / "tools/blob.bin").read_bytes(), b"\x00\x01\xffbinary")
        # every old file the keep list does not protect was wiped (listed or not)
        self.assertFalse((self.root / "app/also_old.py").exists())
        self.assertFalse((self.root / "app/stray_old.py").exists())
        # stamp written, no wipe list on disk, pending removed
        self.assertEqual((self.root / "client_version.txt").read_text(encoding="utf-8").strip(), "H" * 64)
        self.assertFalse((self.root / "client_files.txt").exists())
        self.assertFalse((self.root / "pending.json").exists())
        # staging is gone
        self.assertFalse((self.root / ".temp/update/staging").exists())
        # preserved local data untouched
        self.assertEqual((self.root / "chat_history.db").read_text(encoding="utf-8"), "db")
        self.assertEqual((self.root / ".temp/mine.txt").read_text(encoding="utf-8"), "mine")
        self.assertEqual((self.root / "client_updater/frozen.py").read_text(encoding="utf-8"), "frozen")
        self.assertEqual((self.root / "webview_data/EBWebView/Cookies").read_text(encoding="utf-8"), "cache")
        self.assertEqual((self.root / "client_config/.api_client_keys.json").read_text(encoding="utf-8"),
                         json.dumps([{"email": "a@b.c", "key": "SECRET"}]))
        self.assertTrue(self.conn.closed)

    def test_legacy_server_without_keep_spec_wipes_its_client_files_list(self):
        _write(self.root, "client_files.txt", "app/also_old.py\n")
        conn = _FakeServerConn(self.server, keep=None)
        self._run(conn)
        self.assertFalse((self.root / "app/also_old.py").exists())
        self.assertTrue((self.root / "app/stray_old.py").exists())   # not listed -> kept
        self.assertTrue((self.root / "webview_data/EBWebView/Cookies").exists())

    def test_legacy_server_without_client_files_wipes_nothing(self):
        self._run(_FakeServerConn(self.server, keep=None))
        self.assertTrue((self.root / "app/also_old.py").exists())
        self.assertTrue((self.root / "app/stray_old.py").exists())

    def test_invalid_keep_spec_falls_back_to_the_legacy_wipe(self):
        _write(self.root, "client_files.txt", "app/also_old.py\n")
        self._run(_FakeServerConn(self.server, keep={"dirs": "not-a-list"}))
        self.assertFalse((self.root / "app/also_old.py").exists())
        self.assertTrue((self.root / "app/stray_old.py").exists())

    def test_wire_frames_in_order(self):
        self._run()
        types = [m["type"] for m in self.conn.sent]
        self.assertEqual(types[0], "auth")
        self.assertEqual(self.conn.sent[0]["role_type"], "client")
        self.assertNotIn("protocol_version", self.conn.sent[0])
        self.assertEqual(types[1], "client_update_begin")
        self.assertEqual(types[2:], ["client_update_next"] * (len(self.conn.files) + 1))
        self.assertEqual([m["seq"] for m in self.conn.sent[2:]],
                         list(range(1, len(self.conn.files) + 2)))

    def test_server_error_keeps_pending_and_clears_staging(self):
        conn = _FakeServerConn(self.server, fail_at_seq=2)
        with self.assertRaises(self.updater.UpdateError):
            self._run(conn)
        self.assertTrue((self.root / "pending.json").exists())
        self.updater.clear_staging(str(self.root))
        self.assertFalse((self.root / ".temp/update/staging").exists())
        # wipe already happened: old code is gone (next launch re-pulls everything)
        self.assertFalse((self.root / "app/also_old.py").exists())
        self.assertFalse((self.root / "app/stray_old.py").exists())
        # preserved data survives a failed update
        self.assertEqual((self.root / "chat_history.db").read_text(encoding="utf-8"), "db")

    def test_launcher_is_written_in_place_as_soon_as_it_arrives(self):
        conn = _FakeServerConn(self.server, fail_at_seq=2)
        with self.assertRaises(self.updater.UpdateError):
            self._run(conn)
        # desktop.py travels first and is written to its place as soon as it arrives
        self.assertEqual((self.root / "desktop.py").read_text(encoding="utf-8"), "# new launcher\n")
        self.assertTrue((self.root / "pending.json").exists())

    def test_failed_update_then_next_launch_completes_full_repull(self):
        # First attempt dies mid-pull (seq 2): pending.json stays, staging is left behind.
        with self.assertRaises(self.updater.UpdateError):
            self._run(_FakeServerConn(self.server, fail_at_seq=2))
        self.assertTrue((self.root / "pending.json").exists())
        # The next launch (fresh connection) re-pulls the whole list from seq 1.
        conn = _FakeServerConn(self.server)
        final = self._run(conn)
        self.assertEqual(final, "H" * 64)
        seqs = [m["seq"] for m in conn.sent if m["type"] == "client_update_next"]
        self.assertEqual(seqs, list(range(1, len(conn.files) + 2)))
        self.assertFalse((self.root / "pending.json").exists())
        self.assertEqual((self.root / "app/new.py").read_text(encoding="utf-8"), "brand new\n")
        self.assertFalse((self.root / "app/also_old.py").exists())
        self.assertFalse((self.root / ".temp/update/staging").exists())

    def test_unsafe_path_from_server_aborts(self):
        conn = _FakeServerConn(self.server, unsafe_path="../escape.py")
        with self.assertRaises(self.updater.UpdateError):
            self._run(conn)
        self.assertFalse((self.root.parent / "escape.py").exists())
        self.assertTrue((self.root / "pending.json").exists())

    def test_bad_auth_aborts_before_any_wipe(self):
        conn = _FakeServerConn(self.server, api_key="OTHER")
        with self.assertRaises(self.updater.UpdateError):
            self._run(conn)
        self.assertTrue((self.root / "app/also_old.py").exists())
        self.assertTrue((self.root / "pending.json").exists())


class SafePathTests(UpdaterTreeCase):
    def test_accepts_normal_paths(self):
        self.assertEqual(self.updater.safe_relpath("app/x.py"), "app/x.py")
        self.assertEqual(self.updater.safe_relpath("tools\\builtin\\a.py"), "tools/builtin/a.py")

    def test_rejects_escape_and_protected(self):
        bad = ["", "/abs.py", "C:/x.py", "../x.py", "app/../../x.py",
               ".temp/x.py", "client_updater/x.py", "venv/x.py", "certs/x.pem",
               "tools/runtimes/x.py", "settings.json", "client_config/settings.json",
               "client_config/.api_client_keys.json", "chat_history.db",
               "client_version.txt", "client_files.txt", "pending.json"]
        for rel in bad:
            self.assertIsNone(self.updater.safe_relpath(rel), rel)


class CandidatesTests(UpdaterTreeCase):
    def test_direct_first_then_relay_when_tls_trusted(self):
        settings = {"server_address": "10.0.0.5:8080", "use_relay": True,
                    "relay_host": "relay.example.com", "relay_port": 8443,
                    "relay_verify_ssl_certs": True}
        cands = self.updater.build_candidates(settings, str(self.root))
        self.assertEqual([c["kind"] for c in cands], ["direct", "relay"])
        self.assertEqual((cands[0]["host"], cands[0]["port"]), ("10.0.0.5", 8080))
        self.assertEqual((cands[1]["host"], cands[1]["port"]), ("relay.example.com", 8443))
        self.assertIsNotNone(cands[1]["ssl_context"])

    def test_relay_is_skipped_when_use_relay_is_off(self):
        # Same relay config with trusted TLS, but the user's toggle is off -> direct only.
        for flag in (None, False):
            settings = {"server_address": "10.0.0.5:8080",
                        "relay_host": "relay.example.com", "relay_verify_ssl_certs": True}
            if flag is not None:
                settings["use_relay"] = flag
            cands = self.updater.build_candidates(settings, str(self.root))
            self.assertEqual([c["kind"] for c in cands], ["direct"], flag)

    def test_relay_without_trusted_tls_is_not_offered(self):
        settings = {"server_address": "10.0.0.5:8080", "use_relay": True,
                    "relay_host": "relay.example.com"}
        cands = self.updater.build_candidates(settings, str(self.root))
        self.assertEqual([c["kind"] for c in cands], ["direct"])

    def test_relay_pin_candidate(self):
        settings = {"server_address": "10.0.0.5:8080", "use_relay": True,
                    "relay_host": "relay.example.com", "relay_cert_pin_fingerprint": "sha256/AAAA"}
        cands = self.updater.build_candidates(settings, str(self.root))
        relay = [c for c in cands if c["kind"] == "relay"]
        self.assertEqual(len(relay), 1)
        self.assertEqual(relay[0]["pin"], "sha256/AAAA")

    def test_server_addresses_list_wins_and_dedupes(self):
        settings = {"server_addresses": ["a:1", "b:2"], "server_address": "b:2"}
        cands = self.updater.build_candidates(settings, str(self.root))
        self.assertEqual([(c["host"], c["port"]) for c in cands], [("a", 1), ("b", 2)])

    def test_read_api_key_from_preserved_file(self):
        self.assertEqual(self.updater.read_api_key(str(self.root)), "SECRET")


class UpdaterWiringTests(unittest.TestCase):
    def test_launcher_bat_uses_the_frozen_module(self):
        bat = (CLIENT / "ZZZ_CLIENT.bat").read_text(encoding="utf-8", errors="replace")
        self.assertIn("python -m client_updater %*", bat)
        self.assertNotIn("code_client.py", bat)

    def test_desktop_routes_pending_to_the_updater(self):
        src = (CLIENT / "desktop.py").read_text(encoding="utf-8")
        self.assertIn("pending.json", src)
        self.assertIn('"-m", "client_updater"', src)

    def test_endpoint_hands_over_to_the_updater(self):
        ep = (CLIENT / "app/endpoints.py").read_text(encoding="utf-8")
        self.assertIn('@app.post("/api/client/update/start")', ep)
        self.assertIn("begin_update_handoff(chat_bus)", ep)
        self.assertIn("is_local_request", ep)
        handoff = (CLIENT / "app/updater_handoff.py").read_text(encoding="utf-8")
        self.assertIn("chat_bus.stop_all", handoff)
        self.assertIn('"-m", "client_updater"', handoff)
        self.assertIn("os._exit(0)", handoff)

    def test_ui_has_update_now_button(self):
        js = (CLIENT / "static/ui/client-update.js").read_text(encoding="utf-8")
        self.assertIn("'Update now'", js)
        self.assertIn("/api/client/update/start", js)
        self.assertIn("window.location.reload()", js)

    def test_main_routes_on_pending(self):
        main = (CLIENT / "client_updater/__main__.py").read_text(encoding="utf-8")
        self.assertIn("os.path.exists(PENDING)", main)
        self.assertIn("run_update(CLIENT_ROOT)", main)
        self.assertIn("launch_client(args, new_console=True)", main)

    def test_ws_min_is_stdlib_only(self):
        src = (CLIENT / "client_updater/ws_min.py").read_text(encoding="utf-8")
        for banned in ("import websockets", "import aiohttp", "import asyncio", "import requests"):
            self.assertNotIn(banned, src)
        upd = (CLIENT / "client_updater/updater.py").read_text(encoding="utf-8")
        for banned in ("import websockets", "import aiohttp", "from app", "from client_config",
                       "import asyncio"):
            self.assertNotIn(banned, upd)


if __name__ == "__main__":
    unittest.main()
