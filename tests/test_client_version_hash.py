"""Phase 2 - SERVER-side CLIENT version hash (app/client_dist/version.py).

One hash, computed by the SERVER at startup from the files it owns in CLIENT/:
  - user/runtime data is never hashed (exclusions)
  - the stamp travels in CLIENT/client_version.txt; keep_spec() describes what the
    frozen updater keeps while wiping the rest of the CLIENT folder
  - version_status() compares a presented stamp with the SERVER hash
  - the direct ws auth answers with client_update_required + client_hash, and a
    client_version_check request is handled on the direct and relay paths
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.client_dist import version


def _write(root: Path, rel: str, data: str = "x") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data, encoding="utf-8")


class ManagedFilesTests(unittest.TestCase):
    def test_excludes_user_and_runtime_data(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel in (
                "app/x.py", "static/ui/a.js", "tools/builtin/tool.py",
                "client_config/.api_client_keys.example.json",
                # user config: never owned
                "client_config/settings.json", "client_config/.api_client_keys.json",
                "client_config/addons.json", "client_config/mcp_servers.json",
                "client_config/search_engines.json",
                # runtime data / caches / environments
                "chat_history.db", "chat_history.db-wal", "chat_history.db-shm",
                ".temp/update/staging/x.py", "logs/a.log", "certs/server.crt",
                "venv/Lib/site.py", "tools/runtimes/x.py", "app/__pycache__/x.pyc",
                ".pytest_cache/v", ".ruff_cache/x", "node_modules/a.js",
                "client_updater/updater.py", "webview_data/EBWebView/Default/Cookies",
                "client_version.txt", "client_files.txt", "pending.json",
                # OCR runtime prefix: never hashed / sent / wiped
                "providers/llama/cublasLt64_13.dll", "providers/llama/ggml-cuda.dll",
            ):
                _write(root, rel)
            files = version.managed_files(str(root))
            self.assertEqual(files, [
                "app/x.py",
                "client_config/.api_client_keys.example.json",
                "static/ui/a.js",
                "tools/builtin/tool.py",
            ])

    def test_llama_prefix_is_exact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "providers/llama/cuda.dll")
            _write(root, "providers/llama_sub/x.py")
            _write(root, "other/llama/x.py")
            self.assertEqual(version.managed_files(str(root)),
                             ["other/llama/x.py", "providers/llama_sub/x.py"])

    def test_keep_spec_carries_prefixes(self):
        spec = version.keep_spec()
        self.assertEqual(sorted(spec), ["dirs", "names", "prefixes", "suffixes"])
        self.assertIn("providers/llama", spec["prefixes"])

    def test_dir_exclusion_is_case_insensitive(self):
        # Windows: 'Venv/' or 'CLIENT_UPDATER/' must never be hashed/sent.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "Venv/Lib/site.py")
            _write(root, "CLIENT_UPDATER/updater.py")
            _write(root, "app/x.py")
            self.assertEqual(version.managed_files(str(root)), ["app/x.py"])

    def test_sorted_posix_paths(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "b/z.py")
            _write(root, "a/y.py")
            _write(root, "a/sub/x.py")
            self.assertEqual(version.managed_files(str(root)), ["a/sub/x.py", "a/y.py", "b/z.py"])


class HashTests(unittest.TestCase):
    def test_hash_is_deterministic_and_content_sensitive(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "a.py", "one")
            _write(root, "b/c.js", "two")
            h1, files = version.compute_client_hash(str(root))
            h2, _ = version.compute_client_hash(str(root))
            self.assertEqual(h1, h2)
            self.assertEqual(len(h1), 64)
            self.assertEqual(files, ["a.py", "b/c.js"])
            _write(root, "a.py", "changed")
            h3, _ = version.compute_client_hash(str(root))
            self.assertNotEqual(h1, h3)

    def test_empty_folder_still_has_a_hash(self):
        with tempfile.TemporaryDirectory() as td:
            h, files = version.compute_client_hash(td)
            self.assertEqual(len(h), 64)
            self.assertEqual(files, [])


class RefreshAndStatusTests(unittest.TestCase):
    def tearDown(self):
        version.reset_for_tests()

    def test_refresh_writes_the_stamp_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "a.py", "one")
            _write(root, "client_config/settings.json", "{}")   # user file: not owned
            final = version.refresh_client_version(td)
            self.assertEqual((root / "client_version.txt").read_text(encoding="utf-8").strip(), final)
            self.assertFalse((root / "client_files.txt").exists())
            # The stamp is excluded -> a second refresh gives the same hash.
            self.assertEqual(version.refresh_client_version(td), final)
            self.assertEqual(version.current_hash(), final)
            self.assertEqual(version.current_files(), ["a.py"])

    def test_version_status_compares_presented_stamp(self):
        with tempfile.TemporaryDirectory() as td:
            _write(Path(td), "a.py", "one")
            final = version.refresh_client_version(td)
            self.assertEqual(version.version_status(final),
                             {"client_update_required": False, "client_hash": final})
            self.assertEqual(version.version_status("deadbeef"),
                             {"client_update_required": True, "client_hash": final})
            self.assertTrue(version.version_status("")["client_update_required"])
            self.assertTrue(version.version_status(None)["client_update_required"])

    def test_keep_spec_mirrors_the_exclusions(self):
        spec = version.keep_spec()
        self.assertEqual(sorted(spec), ["dirs", "names", "prefixes", "suffixes"])
        for d in ("client_updater", "webview_data", ".temp", "venv", "certs", "logs"):
            self.assertIn(d, spec["dirs"])
        for n in ("settings.json", ".api_client_keys.json", "pending.json", "client_version.txt"):
            self.assertIn(n, spec["names"])
        for suf in (".db", ".db-wal", ".log", ".pyc", ".tmp"):
            self.assertIn(suf, spec["suffixes"])
        # a file is kept exactly when the SERVER would not own it
        self.assertFalse(version._is_owned("settings.json"))
        self.assertFalse(version._is_owned("chat_history.db"))
        self.assertTrue(version._is_owned("app/x.py"))

    def test_no_server_hash_never_flags_clients(self):
        with mock.patch.object(version, "current_hash", return_value=""):
            self.assertEqual(version.version_status("anything"),
                             {"client_update_required": False, "client_hash": ""})

    def test_version_response_frame(self):
        with tempfile.TemporaryDirectory() as td:
            _write(Path(td), "a.py", "one")
            final = version.refresh_client_version(td)
            frame = version.version_response("other", req_id="r1")
            self.assertEqual(frame, {"type": "client_version_response", "req_id": "r1",
                                     "client_update_required": True, "client_hash": final})
            bare = version.version_response(final)
            self.assertNotIn("req_id", bare)
            self.assertFalse(bare["client_update_required"])


class RealClientFolderAndWiringTests(unittest.TestCase):
    def tearDown(self):
        version.reset_for_tests()

    def test_real_client_folder_has_no_user_or_runtime_files(self):
        root = version.client_dir()
        self.assertTrue(Path(root).is_dir())
        files = version.managed_files(root)
        self.assertGreater(len(files), 300)
        for rel in files:
            self.assertFalse(rel.startswith("venv/"), rel)
            self.assertFalse(rel.startswith("client_updater/"), rel)
            self.assertFalse(rel.startswith("webview_data/"), rel)
            self.assertNotIn("/__pycache__/", rel)
            self.assertFalse(rel.endswith((".db", ".pyc", ".log")), rel)
        for kept in ("client_config/settings.json", "client_config/.api_client_keys.json",
                     "client_version.txt", "client_files.txt", "pending.json"):
            self.assertNotIn(kept, files)

    def test_server_wiring(self):
        repo = Path(__file__).resolve().parents[1]
        code = (repo / "code.py").read_text(encoding="utf-8")
        self.assertIn("refresh_client_version()", code)
        ws_auth = (repo / "app/providers/coolems/direct_ws/ws_auth.py").read_text(encoding="utf-8")
        self.assertIn('version_status(auth_msg.get("client_hash"))', ws_auth)
        self.assertIn('"client_update_required": _client_version["client_update_required"]', ws_auth)
        self.assertIn('"client_hash": _client_version["client_hash"]', ws_auth)
        ws_loop = (repo / "app/providers/coolems/direct_ws/ws_loop.py").read_text(encoding="utf-8")
        self.assertIn('t == "client_version_check"', ws_loop)
        self.assertIn("version_response(msg.get(\"client_hash\"), msg.get(\"req_id\"))", ws_loop)
        relay = (repo / "app/providers/coolems/ws_brain_relay/connection.py").read_text(encoding="utf-8")
        self.assertIn('msg_type == "client_version_check"', relay)
        self.assertIn("version_response(msg.get(\"client_hash\"), msg.get(\"req_id\"))", relay)


if __name__ == "__main__":
    unittest.main()
