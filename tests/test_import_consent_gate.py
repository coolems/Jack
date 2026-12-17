"""Consent gate for blocked native/child-process imports in python_exec (2026-12-09).

When the runtime sandbox's audit hook used to hit ``import ctypes`` (or cffi,
multiprocessing, pty, webbrowser, venv, ensurepip, nt, _winapi, winreg) it raised an
instant PermissionError for EVERY profile, including the admin clean set. Now those
imports go through ``_import_gate``: a consent card (kind="import") is offered ONLY when
BOTH a UI relay is live AND the profile allows native imports (empty blocked-libs set,
i.e. the admin clean set). Otherwise the original hard block stands.

These tests (1) pin that the new kind is wired into every consent list, and (2) exercise
the real child sandbox through its three outcomes: hard-block, ask-then-deny, ask-then-allow.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_sandbox_bootstrap():
    """Exec the data-only _sandbox_bootstrap.py module and return its namespace."""
    spec = importlib.util.spec_from_file_location(
        "sb_under_test", ROOT / "CLIENT" / "tools" / "builtin" / "exec_tools" / "_sandbox_bootstrap.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ImportConsentWiringTests(unittest.TestCase):
    """The 'import' consent kind must exist everywhere a kind is enumerated."""

    def test_config_kind_and_keys(self):
        src = (ROOT / "CLIENT" / "client_config" / "config.py").read_text(encoding="utf-8")
        self.assertIn('"import"', src)
        self.assertIn('"import_consent_auto_approve"', src)
        self.assertIn('"import_consent_auto_approve_seconds"', src)

    def test_consent_dialog_kind(self):
        src = (ROOT / "CLIENT" / "app" / "chat_bus" / "consent_dialog.py").read_text(encoding="utf-8")
        self.assertIn('"import"', src)

    def test_exec_approval_kind_and_flag(self):
        src = (ROOT / "CLIENT" / "app" / "chat_bus" / "exec_approval.py").read_text(encoding="utf-8")
        self.assertIn('"import"', src)
        self.assertIn("allow_import_till_task_done", src)

    def test_sandbox_has_gate_and_flag(self):
        lit = _load_sandbox_bootstrap().SANDBOX_BOOTSTRAP
        self.assertIn("def _import_gate(what, name):", lit)
        self.assertIn("_NATIVE_IMPORT_ALLOWED", lit)
        self.assertIn('"kind": "import"', lit)

    def test_frontend_renders_kind(self):
        js = (ROOT / "CLIENT" / "static" / "ui" / "approval-dialog.js").read_text(encoding="utf-8")
        self.assertIn("import: {", js)
        self.assertIn("'import'", (ROOT / "CLIENT" / "static" / "ui" / "runtime-settings.js").read_text(encoding="utf-8"))


class ImportGateBehaviourTests(unittest.TestCase):
    """Exercise the REAL child sandbox: hard-block vs ask-then-deny vs ask-then-allow."""

    def _run(self, native, decision):
        sb = _load_sandbox_bootstrap().SANDBOX_BOOTSTRAP
        work = tempfile.mkdtemp(prefix="jack_import_gate_", dir=str(ROOT / ".temp"))
        req_dir = os.path.join(work, ".temp", ".jack_netreq")
        os.makedirs(req_dir, exist_ok=True)

        payload = sb + "\n" + "import ctypes\nprint('IMPORT_OK')\n"

        env = os.environ.copy()
        for k in list(env):
            if k.startswith("JACK_PYEXEC_"):
                del env[k]
        env["JACK_PYEXEC_ROOT"] = work
        env["JACK_PYEXEC_NET_CONSENT"] = "1"
        env["JACK_PYEXEC_NATIVE_IMPORT"] = "1" if native else "0"
        env["JACK_PYEXEC_NET_ASK_TIMEOUT"] = "10"
        env["PYTHONUNBUFFERED"] = "1"

        stop = threading.Event()
        seen = set()

        def _relay():
            while not stop.is_set():
                for f in os.listdir(req_dir):
                    if f.endswith(".decision.json") or f in seen or not f.endswith(".json"):
                        continue
                    p = os.path.join(req_dir, f)
                    try:
                        req = json.load(open(p, encoding="utf-8"))
                    except Exception:
                        continue
                    seen.add(f)
                    with open(os.path.join(req_dir, req["request_id"] + ".decision.json"),
                              "w", encoding="utf-8") as fh:
                        json.dump({"request_id": req["request_id"], "decision": decision}, fh)
                time.sleep(0.03)

        t = threading.Thread(target=_relay, daemon=True)
        t.start()
        try:
            proc = subprocess.run([sys.executable, "-"], input=payload, cwd=work, env=env,
                                  capture_output=True, text=True, timeout=30)
        finally:
            stop.set()
            t.join(timeout=2)
        request_files = [f for f in os.listdir(req_dir)
                         if f.endswith(".json") and not f.endswith(".decision.json")]
        return proc.returncode, proc.stdout, proc.stderr, request_files

    def test_restricted_profile_hard_blocks_without_asking(self):
        rc, out, err, reqs = self._run(native=False, decision="allow")
        self.assertEqual(out, "")
        self.assertIn("ctypes", err)
        self.assertIn("is blocked", err)
        self.assertEqual(reqs, [])  # no consent card was offered

    def test_deny_blocks_the_import(self):
        rc, out, err, reqs = self._run(native=True, decision="deny")
        self.assertEqual(out, "")
        self.assertIn("was NOT allowed", err)
        self.assertTrue(reqs, "a request file must be written before the deny")

    def test_allow_lets_the_import_proceed(self):
        rc, out, err, reqs = self._run(native=True, decision="allow")
        self.assertIn("IMPORT_OK", out)
        self.assertTrue(reqs, "a request file must be written before the allow")


if __name__ == "__main__":
    unittest.main()
