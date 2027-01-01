"""Regression tests for python_exec and the file line-ending policy.

Run with:  python -m pytest tests/tool_tests/test_python_exec_regressions.py -v

These tests exercise the REAL tool (a real child process per call), so they catch
the exact failure classes that were reported: decorators, future imports, wrong
traceback line numbers, dropped stderr, line-ending corruption and misleading
error messages.

The tool modules are CLIENT-owned (CLIENT/tools/builtin): the conftest fixture makes
CLIENT the import root for each test and this module's autouse fixture imports them
under that root.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest

import pytest

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORKDIR = os.path.join(_REPO, ".temp", "test_python_exec_regressions")

_MISSING = object()
utils = None
pe = None
normalize_line_endings = None
write_file = None


@pytest.fixture(autouse=True)
def _client_tool_modules(client_app_scope):
    """Import the CLIENT-owned tool modules under the CLIENT import root.

    Module objects are per-test because tests/conftest.py restores sys.modules after
    every test. ``sys.modules['tools.utils']`` is aliased to the on-disk CLIENT utils
    module so tool code that resolves the shared module by name (python_exec reads
    ``sys.modules['tools.utils'].get_working_root``) and the test share one state.
    """
    global utils, pe, normalize_line_endings, write_file
    import importlib

    from _tool_env import load_shared

    # tools.utils / tools.path_guard = the on-disk CLIENT builtin modules, aliased under
    # their runtime names so tool code resolving them by name sees the same state.
    shared = load_shared("utils", "path_guard")
    utils = shared["utils"]
    pe = importlib.import_module("tools.builtin.exec_tools.python_exec")
    write_file = importlib.import_module("tools.builtin.file_tools.write_file").write_file
    normalize_line_endings = utils.normalize_line_endings

    os.makedirs(WORKDIR, exist_ok=True)
    old_root = utils.get_working_root()
    utils.set_working_root(WORKDIR)
    old_blocked = pe.__dict__.get("PYTHON_EXEC_BLOCKED_LIBS", _MISSING)
    os.environ.pop("JACK_PYEXEC_DEBUG", None)
    try:
        yield
    finally:
        utils.set_working_root(old_root)
        if old_blocked is _MISSING:
            pe.__dict__.pop("PYTHON_EXEC_BLOCKED_LIBS", None)
        else:
            pe.PYTHON_EXEC_BLOCKED_LIBS = old_blocked


class PythonExecRegressionTests(unittest.TestCase):
    def setUp(self):
        self.workdir = WORKDIR
        # Admin clean set = skip static guardrails; the runtime sandbox still runs.
        pe.PYTHON_EXEC_BLOCKED_LIBS = []

    def _with_default_blocklist(self):
        """Temporarily remove the injected admin set so DEFAULT_FORBIDDEN_MODULES applies."""
        old = pe.__dict__.pop("PYTHON_EXEC_BLOCKED_LIBS", _MISSING)
        return old

    def _restore_blocklist(self, old):
        if old is _MISSING:
            pe.__dict__.pop("PYTHON_EXEC_BLOCKED_LIBS", None)
        else:
            pe.PYTHON_EXEC_BLOCKED_LIBS = old

    def test_decorated_function_runs(self):
        result = pe.python_exec(
            "def deco(f):\n"
            "    return f\n"
            "\n"
            "@deco\n"
            "def f():\n"
            "    return 7\n"
            "print(f())\n"
        )
        self.assertEqual(result.strip(), "7")

    def test_decorated_class_runs(self):
        result = pe.python_exec(
            "def deco(cls):\n"
            "    cls.tag = 'decorated'\n"
            "    return cls\n"
            "\n"
            "@deco\n"
            "class C:\n"
            "    pass\n"
            "print(C.tag)\n"
        )
        self.assertEqual(result.strip(), "decorated")

    def test_from_future_import_runs(self):
        result = pe.python_exec(
            "from __future__ import annotations\n"
            "def f(x: int) -> int:\n"
            "    return x + 1\n"
            "print(f(1))\n"
        )
        self.assertEqual(result.strip(), "2")

    def test_traceback_uses_user_line_numbers(self):
        result = pe.python_exec("a = 1\nb = 2\nraise ValueError('boom')\n")
        self.assertIn("Your code line 3", result)
        self.assertIn('File "<python_exec>", line 3', result)
        self.assertNotIn("<python_exec_payload>", result)
        self.assertIn("ValueError: boom", result)

    def test_syntax_error_uses_user_line_numbers(self):
        result = pe.python_exec("a = 1\nb = (\n")
        self.assertIn("syntax error at line 2", result)
        self.assertIn('File "<python_exec>", line 2', result)
        self.assertNotIn("<python_exec_payload>", result)

    def test_stderr_is_surfaced_on_success(self):
        result = pe.python_exec(
            "import sys\n"
            "print('out')\n"
            "print('diagnostic-warning', file=sys.stderr)\n"
        )
        self.assertIn("out", result)
        self.assertIn("diagnostic-warning", result)
        self.assertIn("stderr", result)

    def test_output_preserves_leading_whitespace(self):
        result = pe.python_exec("print('  indented output')\n")
        self.assertEqual(result, "  indented output")

    def test_argv0_is_stable(self):
        result = pe.python_exec("import sys\nprint(sys.argv)\n")
        self.assertIn("<python_exec>", result)

    def test_dunder_file_is_defined(self):
        result = pe.python_exec("print(__file__)\n")
        self.assertIn("<python_exec>", result)

    def test_python_exec_writes_lf_not_crlf(self):
        path = os.path.join(self.workdir, "write_lf.txt")
        result = pe.python_exec(
            "p = r'%s'\n"
            "open(p, 'w', encoding='utf-8').write('a\\nb\\nc\\n')\n"
            "print('ok')\n" % path
        )
        self.assertIn("ok", result)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"a\nb\nc\n")

    def test_read_modify_write_keeps_lf(self):
        path = os.path.join(self.workdir, "rmw_lf.txt")
        with open(path, "wb") as fh:
            fh.write(b"a\nb\nc\n")
        result = pe.python_exec(
            "p = r'%s'\n"
            "s = open(p, encoding='utf-8').read()\n"
            "s = s.replace('b', 'B')\n"
            "open(p, 'w', encoding='utf-8').write(s)\n"
            "print('ok')\n" % path
        )
        self.assertIn("ok", result)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"a\nB\nc\n")

    def test_crlf_content_is_not_doubled(self):
        path = os.path.join(self.workdir, "crlf_preserved.txt")
        result = pe.python_exec(
            "p = r'%s'\n"
            "open(p, 'w', encoding='utf-8').write('a\\r\\nb\\r\\n')\n"
            "print('ok')\n" % path
        )
        self.assertIn("ok", result)
        with open(path, "rb") as fh:
            data = fh.read()
        self.assertEqual(data, b"a\r\nb\r\n")
        self.assertNotIn(b"\r\r\n", data)

    def test_pathlib_write_text_has_no_double_cr(self):
        path = os.path.join(self.workdir, "pathlib_write.txt")
        result = pe.python_exec(
            "from pathlib import Path\n"
            "p = Path(r'%s')\n"
            "p.write_text('a\\r\\nb\\r\\n', encoding='utf-8')\n"
            "print('ok')\n" % path
        )
        self.assertIn("ok", result)
        with open(path, "rb") as fh:
            data = fh.read()
        self.assertNotIn(b"\r\r\n", data)

    def test_long_traceback_keeps_exception_message(self):
        lines = ["def f0():\n    raise ValueError('unique-tail-marker')\n"]
        for i in range(1, 120):
            lines.append("def f%d():\n    return f%d()\n" % (i, i - 1))
        lines.append("f119()\n")
        result = pe.python_exec("".join(lines))
        self.assertIn("unique-tail-marker", result)

    def test_exit_3_is_not_reported_as_sandbox_init(self):
        result = pe.python_exec("import sys\nprint('before')\nsys.exit(3)\n")
        self.assertIn("exit(3)", result)
        self.assertNotIn("fail-closed init", result)
        self.assertIn("before", result)

    def test_timeout_keeps_partial_output(self):
        result = pe.python_exec(
            "import time\n"
            "print('started', flush=True)\n"
            "time.sleep(10)\n",
            timeout=1.0,
        )
        self.assertIn("EXECUTION TIMEOUT", result)
        self.assertIn("started", result)
        self.assertIn("partial stdout", result)

    # ---- USER ABORT (UI Abort button -> abort_event in the caller context) ----

    def _with_abort_event(self, event):
        """Install a fake orchestrator context bridge so python_exec sees *event*.

        Mirrors RemoteToolOrchestrator._call_pyexec_with_context: a module anchor
        holding a threading.local whose .context dict carries 'abort_event'.
        """
        import types
        anchor = types.ModuleType(pe._PYEXEC_CTX_KEY)
        anchor.context_local = threading.local()
        anchor.context_local.context = {"abort_event": event}
        return anchor

    def _run_with_late_abort(self, code, delay=0.4):
        """Run *code* and set the abort event after *delay* seconds."""
        import types
        ev = threading.Event()
        anchor = self._with_abort_event(ev)
        sys.modules[pe._PYEXEC_CTX_KEY] = anchor
        try:
            timer = threading.Timer(delay, ev.set)
            timer.start()
            try:
                return pe.python_exec(code, timeout=30.0)
            finally:
                timer.cancel()
        finally:
            sys.modules.pop(pe._PYEXEC_CTX_KEY, None)

    def test_abort_kills_child_and_uses_shared_prefix(self):
        result = self._run_with_late_abort(
            "import time\n"
            "print('partial-marker', flush=True)\n"
            "time.sleep(30)\n"
        )
        # Must start with the config constant (the contract with tool_executor.py),
        # not a hardcoded literal.
        self.assertTrue(result.startswith(pe.PYEXEC_ABORT_RESULT_PREFIX),
                        "aborted result must start with PYEXEC_ABORT_RESULT_PREFIX")
        self.assertIn("partial-marker", result)
        self.assertIn("partial stdout", result)
        self.assertIn("USER DECISION", result)
        self.assertNotIn("EXECUTION TIMEOUT", result)

    def test_abort_event_already_set_aborts_immediately(self):
        ev = threading.Event()
        ev.set()
        t0 = time.time()
        result = self._run_with_late_abort("import time\ntime.sleep(30)\n", delay=0.0)
        self.assertTrue(result.startswith(pe.PYEXEC_ABORT_RESULT_PREFIX))
        self.assertLess(time.time() - t0, 10.0, "pre-set event must abort at once")

    def test_no_abort_event_still_times_out_normally(self):
        # Regression guard: without a context bridge the poll loop must behave
        # exactly as before (timeout path, not abort path).
        result = pe.python_exec("import time\ntime.sleep(10)\n", timeout=1.0)
        self.assertIn("EXECUTION TIMEOUT", result)
        self.assertNotIn(pe.PYEXEC_ABORT_RESULT_PREFIX, result)

    def test_format_aborted_output_shape(self):
        exc = pe.AbortedByUserError(2.5, stdout="half done", stderr="warn")
        out = pe._format_aborted(exc, 300)
        self.assertTrue(out.startswith(pe.PYEXEC_ABORT_RESULT_PREFIX))
        self.assertIn("killed after 2.5s of the 300s allowed", out)
        self.assertIn("--- partial stdout (before abort) ---\nhalf done", out)
        self.assertIn("--- partial stderr (before abort) ---\nwarn", out)
        self.assertIn("Do NOT simply re-run", out)

    # ---- TIMEOUT KILL MUST REACH GRANDCHILDREN (2027-01-01 hang regression) ----

    @staticmethod
    def _pid_alive(pid):
        if os.name == "nt":
            r = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH", "/FO", "CSV"],
                               capture_output=True, text=True, timeout=15)
            return ('"%d"' % pid) in (r.stdout or "")
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    @staticmethod
    def _allow_subprocess_callback(workdir):
        """Consent relay stub: approve every subprocess request via its decision file."""
        req_dir = os.path.join(workdir, ".temp", ".jack_netreq")
        seen = []

        def _cb(req):
            rid = str(req.get("request_id", ""))
            seen.append(rid)
            try:
                with open(os.path.join(req_dir, rid + ".decision.json"), "w", encoding="utf-8") as fh:
                    json.dump({"request_id": rid, "decision": "allow"}, fh)
            except Exception:
                pass
        return _cb, seen

    def test_timeout_kills_grandchild_holding_pipes(self):
        """A grandchild that inherited stdout/stderr must not hang the timeout path.

        2027-01-01: a python_exec(timeout=40) spawned blender.exe; the Windows kill was
        proc.kill() (direct child only) -> blender.exe survived, kept the inherited pipes
        open, the drain threads never saw EOF and _close_proc_pipes() blocked forever on
        BufferedReader.close() -> the tool stayed 'running 2:44 / 0:40' and Abort could
        not stop it."""
        wd = os.path.join(self.workdir, "grandchild_wd")
        os.makedirs(os.path.join(wd, ".temp", ".jack_netreq"), exist_ok=True)
        cb, seen = self._allow_subprocess_callback(wd)
        code = (
            "import subprocess, sys, time\n"
            "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "print('GRANDCHILD-PID=%d' % gc.pid, flush=True)\n"
            "time.sleep(120)\n"
        )
        t0 = time.time()
        with self.assertRaises(subprocess.TimeoutExpired) as cm:
            pe._run_sandboxed_subprocess(pe._wrap_user_code(code), wd, 4.0,
                                         net_ask_callback=cb)
        elapsed = time.time() - t0
        self.assertLess(elapsed, 30.0,
                        "timeout path must return promptly, took %.1fs" % elapsed)
        out = cm.exception.output or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        m = re.search(r"GRANDCHILD-PID=(\d+)", out)
        self.assertIsNotNone(m, "child output missing; got: %r" % out[:500])
        gpid = int(m.group(1))
        alive = True
        for _ in range(25):
            if not self._pid_alive(gpid):
                alive = False
                break
            time.sleep(0.2)
        self.assertFalse(alive, "grandchild pid %d survived the timeout kill" % gpid)
        if seen:
            self.assertFalse(os.path.exists(os.path.join(wd, ".temp", ".jack_netreq",
                                                          seen[0] + ".json")),
                             "the killed path must clean up its consent request file")

    def test_abort_event_reaches_python_exec_without_websocket(self):
        """Abort must still work when the chat's websocket is gone (view reload).

        _call_pyexec_with_context used to set local.context = None unless websocket,
        conversation_id and loop were all present -> abort_event was dropped ->
        python_exec saw no abort event and the UI Abort button did nothing."""
        from tools.remote_tools.orchestrator import RemoteToolOrchestrator
        ev = threading.Event()
        seen = {}

        def fake_tool(**kwargs):
            seen["ctx"] = pe._get_caller_context()
            return "ok"

        try:
            result = RemoteToolOrchestrator._call_pyexec_with_context(
                fake_tool, {}, websocket=None, conversation_id="conv-x", loop=None,
                cycle=None, abort_event=ev)
            self.assertEqual(result, "ok")
            ctx = seen.get("ctx")
            self.assertIsInstance(ctx, dict)
            self.assertIs(ctx.get("abort_event"), ev)
            # No websocket -> the network-consent relay must stay off (same as before).
            self.assertIsNone(pe._make_net_ask_callback(ctx, self.workdir))
            # The context is thread-local state: cleared when the call returns.
            self.assertIsNone(pe._get_caller_context())
        finally:
            sys.modules.pop(pe._PYEXEC_CTX_KEY, None)

    def test_invalid_timeout_has_clear_message(self):
        result = pe.python_exec("print(1)\n", timeout="soon")
        self.assertIn("timeout must be a number", result)

    # ---- EXPLAIN STASH IS PER CALL (not a process-global list) ----

    def test_explain_stash_is_per_call_context(self):
        """One call's Explain instruction must never drain into another call's result."""
        ctx_a = {"abort_event": None}
        ctx_b = {"abort_event": None}
        pe.stash_explain_instruction("explain-A", ctx_a)
        self.assertEqual(pe.drain_explain_instructions(ctx_b), "")
        self.assertIn("explain-A", pe.drain_explain_instructions(ctx_a))
        self.assertEqual(pe.drain_explain_instructions(ctx_a), "")

    def test_explain_stash_resolves_thread_context_when_ctx_omitted(self):
        """Without an explicit ctx both helpers use the call's thread-local context."""
        import types
        anchor = types.ModuleType(pe._PYEXEC_CTX_KEY)
        anchor.context_local = threading.local()
        ctx = {"abort_event": None}
        anchor.context_local.context = ctx
        sys.modules[pe._PYEXEC_CTX_KEY] = anchor
        try:
            pe.stash_explain_instruction("explain-T")
            self.assertIn("explain-T", pe.drain_explain_instructions())
            self.assertNotIn(pe._EXPLAIN_CTX_KEY, ctx)
        finally:
            sys.modules.pop(pe._PYEXEC_CTX_KEY, None)

    def test_path_scope_allows_route_strings(self):
        old = self._with_default_blocklist()
        try:
            result = pe.python_exec("print('/api/v1/users')\n")
        finally:
            self._restore_blocklist(old)
        self.assertIn("/api/v1/users", result)
        self.assertNotIn("EXECUTION BLOCKED", result)

    def test_path_scope_blocks_open_outside_root(self):
        old = self._with_default_blocklist()
        try:
            result = pe.python_exec("open('/etc/passwd').read()\n")
        finally:
            self._restore_blocklist(old)
        self.assertIn("EXECUTION BLOCKED by path-scope guardrail", result)
        self.assertIn("/etc/passwd", result)

    def test_socket_sendfile_is_blocked(self):
        # M7 regression: the guard raised PermissionError but ended with an unreachable
        # `return _sock_orig_sf(...)`, so nothing proved it actually fires. Run it for real
        # in a sandboxed child.
        result = pe.python_exec(
            "import socket\n"
            "s = socket.socket()\n"
            "try:\n"
            "    s.sendfile(None)\n"
            "    print('NOT-BLOCKED')\n"
            "except PermissionError as exc:\n"
            "    print('BLOCKED:', exc)\n"
            "finally:\n"
            "    s.close()\n"
        )
        self.assertNotIn("NOT-BLOCKED", result)
        self.assertIn("BLOCKED:", result)
        self.assertIn("socket sendfile is blocked", result)

    def test_write_file_normalizes_to_lf(self):
        msg = write_file(filename="normalized.txt", content="a\r\nb\r\r\nc", path="")
        self.assertIn("LF line endings", msg)
        with open(os.path.join(self.workdir, "normalized.txt"), "rb") as fh:
            self.assertEqual(fh.read(), b"a\nb\nc")

    def test_write_file_keeps_crlf_for_batch_files(self):
        msg = write_file(filename="run.bat", content="echo a\necho b\n", path="")
        self.assertIn("CRLF line endings", msg)
        with open(os.path.join(self.workdir, "run.bat"), "rb") as fh:
            self.assertEqual(fh.read(), b"echo a\r\necho b\r\n")

    def test_write_file_rejects_unknown_mode(self):
        msg = write_file(filename="x.txt", content="x", path="", mode="x")
        self.assertIn("mode must be 'w'", msg)

    def test_normalizer_repairs_double_cr(self):
        self.assertEqual(normalize_line_endings("a\r\r\nb", "x.py"), "a\nb")
        self.assertEqual(normalize_line_endings("a\r\nb\r\nc", "x.py"), "a\nb\nc")
        self.assertEqual(normalize_line_endings("a\nb", "x.bat"), "a\r\nb")


if __name__ == "__main__":
    unittest.main(verbosity=2)
