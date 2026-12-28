"""H1 - direct-mode TLS verification guard tests.

Covers the fix for H1 ("Direct-mode link ships the API key over unverified TLS by
default"):

  * CLIENT ssl_helper._build_direct_ssl_context - trust order pin > CA verify > unverified;
  * CLIENT bootstrap startup warning when direct mode runs unverified against a
    non-loopback SERVER address (silent for loopback / relay / verified / pinned);
  * SERVER _is_loopback_host + _warn_unverified_direct_tls (ERROR-level notice naming the
    certificate's SHA-256 pin) and its call site inside _run_direct_ws_server;
  * the frozen updater's direct candidate carries settings.json
    'direct_cert_pin_fingerprint'.
"""

import asyncio
import base64
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _client_imports import client_import_root

REPO = Path(__file__).resolve().parents[1]
CLIENT = REPO / "CLIENT"

_PIN = "sha256/" + base64.b64encode(b"\x01" * 32).decode()


def _write_self_signed_cert(directory: Path) -> Path:
    """Create a tiny self-signed cert (EC P-256) for fingerprint tests."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "coolems-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    cert_file = directory / "test_cert.pem"
    cert_file.write_bytes(cert.public_bytes(Encoding.PEM))
    return cert_file


def _write_pseudo_pem(directory: Path) -> Path:
    """PEM-shaped cert file whose body is arbitrary DER bytes (stdlib only)."""
    pem = ("-----BEGIN CERTIFICATE-----\n"
           + base64.b64encode(b"\x30\x82coolems-test-der").decode()
           + "\n-----END CERTIFICATE-----\n")
    path = directory / "pseudo_cert.pem"
    path.write_text(pem, encoding="ascii")
    return path


class ClientDirectSslContextTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from app.providers.coolems_client import ssl_helper
        self.h = ssl_helper

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def test_default_stays_unverified(self):
        ctx = self.h._build_direct_ssl_context(False, "")
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)

    def test_verify_flag_builds_verifying_context(self):
        ctx = self.h._build_direct_ssl_context(True, "")
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertFalse(ctx.check_hostname)

    def test_pin_authenticates_the_cert_without_a_ca(self):
        from app.providers.coolems_client.ssl_pinning import PinnedSSLContext
        ctx = self.h._build_direct_ssl_context(False, _PIN)
        self.assertIsInstance(ctx, PinnedSSLContext)
        self.assertEqual(ctx._pin, _PIN)

    def test_pin_wins_over_ca_verification(self):
        from app.providers.coolems_client.ssl_pinning import PinnedSSLContext
        ctx = self.h._build_direct_ssl_context(True, _PIN)
        self.assertIsInstance(ctx, PinnedSSLContext)

    def test_unusable_pin_falls_back_with_a_warning(self):
        # mock the logger objects (assertLogs is blind here: the suite's "COOLEMS" logger
        # sits at ERROR because repo-root code.py shadows stdlib `code` for pdb).
        from app.providers.coolems_client import ssl_pinning
        with mock.patch.object(ssl_pinning.logger, "warning") as pin_warn, \
             mock.patch.object(self.h.logger, "warning") as hl_warn:
            ctx = self.h._build_direct_ssl_context(False, "not-a-valid-pin")
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertEqual(pin_warn.call_count, 1)
        self.assertEqual(hl_warn.call_count, 1)


class BootstrapDirectTlsWarningTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        import client_config
        from app.providers import bootstrap
        self.cc = client_config
        self.bs = bootstrap
        self._saved_warned = bootstrap._direct_tls_warned
        bootstrap._direct_tls_warned = False

    def tearDown(self):
        self.bs._direct_tls_warned = self._saved_warned
        self._scope.__exit__(None, None, None)

    def _warn(self, *, times=1, mode="direct", addrs=("192.168.17.120:8080",),
              verify=False, pin=""):
        with mock.patch.object(self.cc, "get_connection_mode", return_value=mode), \
             mock.patch.object(self.cc, "get_server_address_list", return_value=list(addrs)), \
             mock.patch.object(self.cc, "get_direct_cert_pin_fingerprint", return_value=pin), \
             mock.patch.object(self.cc, "COOLEMS_DIRECT_VERIFY_SSL_CERTS", verify), \
             mock.patch.object(self.bs.logger, "warning") as w:
            for _ in range(times):
                self.bs._warn_unverified_direct_tls_once()
        return w

    def test_non_loopback_unverified_direct_warns(self):
        w = self._warn()
        self.assertEqual(w.call_count, 1)
        text = w.call_args[0][0] % w.call_args[0][1:]
        self.assertIn("SECURITY", text)
        self.assertIn("192.168.17.120:8080", text)
        self.assertIn("direct_cert_pin_fingerprint", text)
        self.assertIn("COOLEMS_DIRECT_VERIFY_SSL_CERTS", text)

    def test_loopback_only_is_silent(self):
        for addrs in (("localhost:8080",), ("127.0.0.1:8080",), ("[::1]:8080",),
                      ("localhost:8080", "127.0.0.1:8080")):
            self.bs._direct_tls_warned = False
            w = self._warn(addrs=addrs)
            self.assertEqual(w.call_count, 0, addrs)

    def test_relay_mode_is_silent(self):
        w = self._warn(mode="web_relay")
        self.assertEqual(w.call_count, 0)

    def test_verification_enabled_is_silent(self):
        w = self._warn(verify=True)
        self.assertEqual(w.call_count, 0)

    def test_pin_configured_is_silent(self):
        w = self._warn(pin=_PIN)
        self.assertEqual(w.call_count, 0)

    def test_mixed_list_names_only_the_non_local_address(self):
        w = self._warn(addrs=("localhost:8080", "10.1.2.3:8080"))
        self.assertEqual(w.call_count, 1)
        self.assertEqual(w.call_args[0][1], "10.1.2.3:8080")
        self.assertNotIn("localhost", w.call_args[0][1])

    def test_warning_fires_once(self):
        w = self._warn(times=3)
        self.assertEqual(w.call_count, 1)


class BootstrapHostHelpersTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from app.providers import bootstrap
        self.bs = bootstrap

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def test_host_of_address(self):
        self.assertEqual(self.bs._host_of_address("192.168.1.5:8080"), "192.168.1.5")
        self.assertEqual(self.bs._host_of_address("[::1]:8080"), "::1")
        self.assertEqual(self.bs._host_of_address("localhost"), "localhost")

    def test_is_loopback_host(self):
        for h in ("127.0.0.1", "127.5.6.7", "::1", "localhost", "LOCALHOST"):
            self.assertTrue(self.bs._is_loopback_host(h), h)
        for h in ("0.0.0.0", "::", "192.168.1.5", "example.com", ""):
            self.assertFalse(self.bs._is_loopback_host(h), h)


class ServerDirectTlsNoticeTests(unittest.TestCase):
    def test_is_loopback_host(self):
        from app.providers.coolems import server_provider as sp
        for h in ("127.0.0.1", "127.9.9.9", "::1", "[::1]", "localhost", "LOCALHOST"):
            self.assertTrue(sp._is_loopback_host(h), h)
        for h in ("0.0.0.0", "::", "192.168.1.5", "10.0.0.1", "example.com", ""):
            self.assertFalse(sp._is_loopback_host(h), h)

    def test_fingerprint_matches_the_shared_pin_normalizer(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("cryptography not installed")
        from app.providers.coolems import ssl_context
        from app.providers.coolems.ssl_pinning import _normalize_pin
        with tempfile.TemporaryDirectory() as td:
            cert = _write_self_signed_cert(Path(td))
            pin = ssl_context.direct_ws_cert_fingerprint(str(cert), str(cert))
            self.assertTrue(pin.startswith("sha256/"))
            self.assertEqual(pin, _normalize_pin(str(cert)))

    def test_missing_cert_fingerprint_is_empty(self):
        from app.providers.coolems import ssl_context
        self.assertEqual(
            ssl_context.direct_ws_cert_fingerprint("/nonexistent/x.pem", "/nonexistent/x.key"), "")

    def test_fingerprint_is_sha256_of_the_pem_der(self):
        import hashlib
        from app.providers.coolems import ssl_context
        with tempfile.TemporaryDirectory() as td:
            cert = _write_pseudo_pem(Path(td))
            pin = ssl_context.direct_ws_cert_fingerprint(str(cert), str(cert))
        expected = "sha256/" + base64.b64encode(
            hashlib.sha256(b"\x30\x82coolems-test-der").digest()).decode()
        self.assertEqual(pin, expected)

    def test_warn_is_error_level_and_names_the_pin(self):
        from app.providers.coolems import server_provider as sp
        from app.providers.coolems import ssl_context
        with tempfile.TemporaryDirectory() as td:
            cert = _write_pseudo_pem(Path(td))
            pin = ssl_context.direct_ws_cert_fingerprint(str(cert), str(cert))
            self.assertTrue(pin.startswith("sha256/"))
            with mock.patch.object(sp.logger, "error") as err:
                sp._warn_unverified_direct_tls("0.0.0.0", str(cert), str(cert))
        self.assertEqual(err.call_count, 1)
        text = err.call_args[0][0] % err.call_args[0][1:]
        self.assertIn("SECURITY", text)
        self.assertIn(pin, text)
        self.assertIn("0.0.0.0", text)
        self.assertIn("direct_cert_pin_fingerprint", text)


class _FakeServeCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc_info):
        return False


class DirectWsServerNoticeWiringTests(unittest.TestCase):
    def _run_server(self, host):
        from app.providers.coolems import server_provider as sp
        holder = object.__new__(sp.CoolemsServerProvider)
        holder._running = False
        holder._listening_event = asyncio.Event()
        holder._handle_direct_ws_client = lambda ws: None
        with mock.patch.object(sp, "_create_direct_ws_ssl_context", return_value=object()), \
             mock.patch.object(sp, "COOLEMS_SERVER_HOST", host), \
             mock.patch.object(sp, "_warn_unverified_direct_tls") as warn, \
             mock.patch("websockets.serve", return_value=_FakeServeCtx()):
            asyncio.run(holder._run_direct_ws_server())
        return warn

    def test_non_loopback_bind_logs_the_notice(self):
        warn = self._run_server("0.0.0.0")
        self.assertEqual(warn.call_count, 1)
        self.assertEqual(warn.call_args[0][0], "0.0.0.0")

    def test_loopback_bind_is_silent(self):
        warn = self._run_server("127.0.0.1")
        self.assertEqual(warn.call_count, 0)

    def test_source_guard_present(self):
        src = (REPO / "app/providers/coolems/server_provider.py").read_text(encoding="utf-8")
        self.assertIn("if not tls_notice_logged and not _is_loopback_host(host):", src)
        self.assertIn(
            "_warn_unverified_direct_tls(host, COOLEMS_DIRECT_WS_CERT_PATH, COOLEMS_DIRECT_WS_KEY_PATH)",
            src)


class StartupWiringTests(unittest.TestCase):
    def test_bootstrap_framework_calls_the_warning(self):
        src = (CLIENT / "app/providers/bootstrap.py").read_text(encoding="utf-8")
        self.assertIn("_warn_unverified_direct_tls_once()", src)
        self.assertIn(
            "_build_direct_ssl_context(COOLEMS_DIRECT_VERIFY_SSL_CERTS, get_direct_cert_pin_fingerprint())",
            src)

    def test_provider_direct_context_uses_the_shared_builder(self):
        src = (CLIENT / "app/providers/coolems_client/client_provider/provider_class.py").read_text(
            encoding="utf-8")
        self.assertIn(
            "_build_direct_ctx(COOLEMS_DIRECT_VERIFY_SSL_CERTS, get_direct_cert_pin_fingerprint())",
            src)


class UpdaterDirectPinTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from client_updater import updater
        self.updater = updater

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def test_direct_candidate_carries_the_pin(self):
        settings = {"server_address": "10.0.0.5:8080", "direct_cert_pin_fingerprint": _PIN}
        cands = self.updater.build_candidates(settings, str(REPO / "CLIENT"))
        direct = [c for c in cands if c["kind"] == "direct"]
        self.assertEqual(len(direct), 1)
        self.assertEqual(direct[0]["pin"], _PIN)

    def test_direct_candidate_without_pin_stays_unpinned(self):
        settings = {"server_address": "10.0.0.5:8080"}
        cands = self.updater.build_candidates(settings, str(REPO / "CLIENT"))
        direct = [c for c in cands if c["kind"] == "direct"]
        self.assertEqual(direct[0]["pin"], "")


if __name__ == "__main__":
    unittest.main()
