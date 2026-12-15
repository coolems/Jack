"""Phase 4 - relay settings live in the preserved settings.json.

The user controls the relay with the `use_relay` toggle (no hardcoded kill switch);
the relay TLS knobs (`relay_verify_ssl_certs`, `relay_cert_pin_fingerprint`) are read live
from settings.json by the main client; the frozen updater mirrors the same toggle.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "CLIENT"


class RelayConfigTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        self.cfg = __import__("client_config.config", fromlist=["config"])
        self._td = tempfile.TemporaryDirectory()
        self.settings = Path(self._td.name) / "settings.json"
        self._patch = mock.patch.object(self.cfg, "_SETTINGS_FILE", str(self.settings))
        self._patch.start()
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        os.environ.pop("COOLEMS_CONNECTION_MODE", None)

    def tearDown(self):
        self._env.stop()
        self._patch.stop()
        self._td.cleanup()
        self._scope.__exit__(None, None, None)

    def _write(self, data):
        self.settings.write_text(json.dumps(data), encoding="utf-8")

    def test_no_hardcoded_relay_switch_or_constants(self):
        for name in ("WEB_RELAY_UI_ENABLED", "WEB_RELAY_VERIFY_SSL_CERTS", "WEB_RELAY_CERT_PIN_FINGERPRINT"):
            self.assertFalse(hasattr(self.cfg, name), name)

    def test_connection_mode_follows_use_relay(self):
        self._write({"use_relay": True})
        self.assertEqual(self.cfg.get_connection_mode(), "web_relay")
        self._write({"use_relay": False})
        self.assertEqual(self.cfg.get_connection_mode(), "direct")
        self._write({})
        self.assertEqual(self.cfg.get_connection_mode(), "direct")
        self._write({"use_relay": "yes"})   # only a real bool enables the relay
        self.assertEqual(self.cfg.get_connection_mode(), "direct")

    def test_env_override_still_wins(self):
        self._write({"use_relay": False})
        with mock.patch.dict(os.environ, {"COOLEMS_CONNECTION_MODE": "web_relay"}):
            self.assertEqual(self.cfg.get_connection_mode(), "web_relay")
        self._write({"use_relay": True})
        with mock.patch.dict(os.environ, {"COOLEMS_CONNECTION_MODE": "direct"}):
            self.assertEqual(self.cfg.get_connection_mode(), "direct")

    def test_relay_tls_getters_read_settings_live(self):
        self._write({"relay_verify_ssl_certs": True, "relay_cert_pin_fingerprint": "sha256/AAAA"})
        self.assertTrue(self.cfg.get_relay_verify_ssl_certs())
        self.assertEqual(self.cfg.get_relay_cert_pin_fingerprint(), "sha256/AAAA")
        self._write({"relay_verify_ssl_certs": False})
        self.assertFalse(self.cfg.get_relay_verify_ssl_certs())
        self.assertEqual(self.cfg.get_relay_cert_pin_fingerprint(), "")
        self._write({"relay_verify_ssl_certs": "true"})
        self.assertFalse(self.cfg.get_relay_verify_ssl_certs())

    def test_client_config_exports_new_getters(self):
        with client_import_root():
            cc = __import__("client_config")
            for name in ("get_relay_verify_ssl_certs", "get_relay_cert_pin_fingerprint", "get_connection_mode"):
                self.assertTrue(hasattr(cc, name), name)
            for name in ("WEB_RELAY_UI_ENABLED", "WEB_RELAY_VERIFY_SSL_CERTS", "WEB_RELAY_CERT_PIN_FINGERPRINT"):
                self.assertFalse(hasattr(cc, name), name)


class RelayWiringTests(unittest.TestCase):
    def test_provider_and_bootstrap_use_the_settings_getters(self):
        for rel in ("app/providers/bootstrap.py",
                    "app/providers/coolems_client/client_provider/provider_class.py"):
            src = (CLIENT / rel).read_text(encoding="utf-8")
            self.assertIn("get_relay_verify_ssl_certs()", src, rel)
            self.assertIn("get_relay_cert_pin_fingerprint()", src, rel)
            self.assertNotIn("WEB_RELAY_VERIFY_SSL_CERTS", src, rel)
            self.assertNotIn("WEB_RELAY_CERT_PIN_FINGERPRINT", src, rel)

    def test_settings_router_uses_toggle_and_new_keys(self):
        src = (CLIENT / "app/routers/agent/settings.py").read_text(encoding="utf-8")
        self.assertNotIn("WEB_RELAY_UI_ENABLED", src)
        self.assertNotIn("web_relay_ui_enabled", src)
        self.assertIn('if "use_relay" in data', src)
        self.assertIn('"relay_verify_ssl_certs"', src)
        self.assertIn('"relay_cert_pin_fingerprint"', src)
        self.assertIn('current.get("use_relay") is True', src)
        self.assertIn('settings["use_relay"] = settings.get("use_relay") is True', src)

    def test_ui_has_relay_toggle_and_fields(self):
        html = (CLIENT / "static/main_page/06-settings-auth.html").read_text(encoding="utf-8")
        js = (CLIENT / "static/ui/api-key.js").read_text(encoding="utf-8")
        for needle in ('id="useRelayToggle"', 'id="relayHostInput"', 'id="relayPortInput"',
                       'id="relayVerifySslCheckbox"', 'id="relayCertPinInput"'):
            self.assertIn(needle, html)
        self.assertNotIn("connModeRelay", html)
        self.assertNotIn("connModeRelay", js)
        for needle in ("use_relay:", "relay_verify_ssl_certs:", "relay_cert_pin_fingerprint:",
                       "useRelayToggle"):
            self.assertIn(needle, js)


if __name__ == "__main__":
    unittest.main()
