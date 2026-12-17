"""Phase 2 - CLIENT side of the version announce (client_config/client_version.py).

The CLIENT never computes a hash: it reads the stamp that travelled with its copy
(client_version.txt), presents it in the ONE shared auth frame, and stores the SERVER's
verdict. Also pins the wiring: every auth frame uses auth_frame(), the boot socket asks
client_version_check, the status endpoint is public, and the UI banner assets exist.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "CLIENT"


class ClientVersionStampTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from client_config import client_version
        self.cv = client_version
        self.cv.reset()

    def tearDown(self):
        self.cv.reset()
        self._scope.__exit__(None, None, None)

    def test_read_stamp_missing_file_is_empty(self):
        with mock.patch.object(self.cv, "VERSION_FILE", str(Path(tempfile.gettempdir()) / "no_such_stamp_file.txt")):
            self.assertEqual(self.cv.read_stamp(), "")

    def test_auth_frame_carries_the_stamp(self):
        with tempfile.TemporaryDirectory() as td:
            stamp = Path(td) / "client_version.txt"
            stamp.write_text("abc123\n", encoding="utf-8")
            with mock.patch.object(self.cv, "VERSION_FILE", str(stamp)):
                frame = self.cv.auth_frame("K")
        self.assertEqual(frame, {"type": "auth", "api_key": "K", "role_type": "client", "client_hash": "abc123"})

    def test_record_server_transitions(self):
        # A relay auth_ok has neither version field -> ignored.
        self.assertFalse(self.cv.record_server({"type": "auth_ok", "role": "user"}))
        self.assertFalse(self.cv.snapshot()["checked"])
        self.assertEqual(self.cv.snapshot()["server_hash"], "")
        # First "update required" verdict -> transition True (UI push happens once).
        self.assertTrue(self.cv.record_server({"client_update_required": True, "client_hash": "srv1"}))
        self.assertFalse(self.cv.record_server({"client_update_required": True, "client_hash": "srv1"}))
        snap = self.cv.snapshot()
        self.assertTrue(snap["update_required"])
        self.assertEqual(snap["server_hash"], "srv1")
        self.assertTrue(snap["checked"])
        # A later "in sync" verdict clears it.
        self.assertFalse(self.cv.record_server({"client_update_required": False, "client_hash": "srv2"}))
        self.assertFalse(self.cv.snapshot()["update_required"])
        self.assertEqual(self.cv.snapshot()["server_hash"], "srv2")

    def test_snapshot_shape(self):
        with mock.patch.object(self.cv, "read_stamp", return_value="local1"):
            snap = self.cv.snapshot()
        self.assertEqual(set(snap), {"update_required", "client_hash", "server_hash", "checked"})
        self.assertEqual(snap["client_hash"], "local1")
        self.assertFalse(snap["update_required"])


class ClientVersionWiringTests(unittest.TestCase):
    def test_every_auth_frame_uses_the_shared_builder(self):
        offenders = []
        for p in CLIENT.rglob("*.py"):
            if "__pycache__" in p.parts or "venv" in p.parts:
                continue
            src = p.read_text(encoding="utf-8", errors="ignore")
            if '"type": "auth"' in src and p.name != "client_version.py":
                # allowed mentions: the documentation comment in sensitive_filter, and the
                # FROZEN updater - it may not import updatable client_config, so it sends
                # its own minimal auth frame {type, api_key, role_type: "client"}.
                rel = str(p.relative_to(CLIENT))
                if p.name != "sensitive_filter.py" and rel.replace("\\", "/") != "client_updater/updater.py":
                    offenders.append(rel)
        self.assertEqual(offenders, [])

    def test_bootstrap_asks_client_version_check(self):
        src = (CLIENT / "app/providers/bootstrap.py").read_text(encoding="utf-8")
        self.assertIn('"type": "client_version_check"', src)
        self.assertIn('"client_version_response"', src)
        self.assertIn('auth_frame(api_key)', src)

    def test_apply_auth_info_records_verdict(self):
        src = (CLIENT / "app/providers/coolems_client/__init__.py").read_text(encoding="utf-8")
        self.assertIn("_cv.record_server(auth_response)", src)
        self.assertIn("_cv.notify_ui()", src)

    def test_status_endpoint_and_public_path(self):
        ep = (CLIENT / "app/endpoints.py").read_text(encoding="utf-8")
        self.assertIn('@app.get("/api/client/update/status")', ep)
        self.assertIn("client_version.snapshot()", ep)
        auth = (CLIENT / "app/auth.py").read_text(encoding="utf-8")
        self.assertIn('CLIENT_UPDATE_STATUS_PATH = "/api/client/update/status"', auth)
        self.assertIn("if path == CLIENT_UPDATE_STATUS_PATH and scope.get(\"method\", \"GET\").upper() == \"GET\":", auth)

    def test_ui_banner_assets_wired(self):
        js = (CLIENT / "static/ui/client-update.js").read_text(encoding="utf-8")
        self.assertIn("/api/client/update/status", js)
        self.assertIn("update_required", js)
        html = (CLIENT / "static/main_page/13-script-includes.html").read_text(encoding="utf-8")
        self.assertIn("/static/ui/client-update.js", html)
        css = (CLIENT / "static/ui/styles.css").read_text(encoding="utf-8")
        self.assertIn("css/client-update-banner.css", css)
        self.assertTrue((CLIENT / "static/ui/css/client-update-banner.css").is_file())
        self.assertIn(".client-update-banner", (CLIENT / "static/ui/css/client-update-banner.css").read_text(encoding="utf-8"))

    def test_timeout_constant_exported(self):
        with client_import_root():
            import client_config
            self.assertGreater(client_config.CLIENT_VERSION_CHECK_TIMEOUT, 0)


if __name__ == "__main__":
    unittest.main()
