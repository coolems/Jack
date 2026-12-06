"""Unit tests for CLIENT/logic/loop_guard.py (LoopGuard duplicate-call detection)."""
import asyncio
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

CLIENT_ROOT = Path(__file__).resolve().parents[1] / 'CLIENT'

spec = importlib.util.spec_from_file_location(
    'loop_guard_under_test', CLIENT_ROOT / 'logic' / 'loop_guard.py')
loop_guard_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loop_guard_mod)
LoopGuard = loop_guard_mod.LoopGuard


def _stub(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


async def _noop(*_a, **_k):
    return None


class ReactLoopIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """The guard must be wired into EVERY result path of _execute_single_tool_call.

    react_loop's package __init__ pulls the whole runtime (providers, orchestrator), which
    is not installed here - so its leaf dependencies are stubbed and ONLY the real module
    file is loaded under a synthetic package name. The code under test stays untouched.
    """

    @classmethod
    def setUpClass(cls):
        if str(CLIENT_ROOT) not in sys.path:
            sys.path.insert(0, str(CLIENT_ROOT))
        pkg = "rl_pkg"
        sys.modules.setdefault(pkg, _stub(pkg, __path__=[str(CLIENT_ROOT / 'logic')]))
        deps = {
            f"{pkg}.base_mode": {"push_token_stats": _noop, "check_stop_event": lambda c: None},
            f"{pkg}.provider_call": {"call_provider_with_retry": _noop},
            f"{pkg}.context_report": {"build_budget_report": lambda *a, **k: "", "log_budget": lambda *a, **k: None},
            f"{pkg}.read_tasks": {"ReadTasks": type("ReadTasks", (), {
                "__init__": lambda s: None, "handle": _noop, "close": _noop})},
            f"{pkg}.tool_lock": {"tool_lock": lambda o: asyncio.sleep(0), "SCREEN_BROWSER_TOOLS": set()},
            f"{pkg}.user_intent": {"steer_header_for": lambda t: ""},
            f"{pkg}.tool_arguments": {"argument_problem": lambda a, s: None,
                                      "input_error": lambda n, p: f"invalid args for {n}: {p}"},
            f"{pkg}.tool_markup": {"parse_markup_tool_calls": lambda t: [],
                                   "looks_like_tool_markup": lambda t: False},
        }
        saved_path = {}
        for name, attrs in deps.items():
            saved_path[name] = sys.modules.get(name)
            sys.modules[name] = _stub(name, **attrs)
        # app.providers.coolems_client.errors.ContextWindowExceededError
        class ContextWindowExceededError(Exception):
            pass
        for name in ("app", "app.providers", "app.providers.coolems_client",
                     "app.providers.coolems_client.errors"):
            saved_path[name] = sys.modules.get(name)
            sys.modules[name] = _stub(name)
        sys.modules["app.providers.coolems_client.errors"].ContextWindowExceededError = \
            ContextWindowExceededError
        # client_config constants used by react_loop at import time
        saved_path['client_config'] = sys.modules.get('client_config')
        sys.modules['client_config'] = _stub('client_config',
            AGENTIC_MAX_TOOL_ITERATIONS=50, AGENTIC_MAX_THINKING_ITERATIONS=2,
            AGENTIC_TOKEN_WARNING_THRESHOLD=0.9, AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION=0.85,
            AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS=3, AGENTIC_MAX_TOOL_ARGS_CHARS=16000,
            AGENTIC_TRUNCATION_RESUME_THINKING=False, get_context_window=lambda: 200000)
        saved_path['utils.history_manager'] = sys.modules.get('utils.history_manager')
        saved_path['utils.history_trimmer'] = sys.modules.get('utils.history_trimmer')
        saved_path['utils.token_counter'] = sys.modules.get('utils.token_counter')
        utils_pkg = types.ModuleType('utils'); utils_pkg.__path__ = []
        saved_path.setdefault('utils', sys.modules.get('utils'))
        sys.modules['utils'] = utils_pkg
        sys.modules['utils.history_manager'] = _stub(
            'utils.history_manager', max_history_tokens=lambda: 180000,
            invalidate_message_tokens=lambda m: None)
        sys.modules['utils.history_trimmer'] = _stub(
            'utils.history_trimmer', safe_trim_history=lambda *a, **k: a[0],
            get_token_count=lambda m: len(json.dumps(m)) // 4)
        sys.modules['utils.token_counter'] = _stub(
            'utils.token_counter', refresh_exact_token_cache=_noop)

        spec_rl = importlib.util.spec_from_file_location(
            f"{pkg}.react_loop", CLIENT_ROOT / 'logic' / 'react_loop.py')
        cls.rl = importlib.util.module_from_spec(spec_rl)
        try:
            spec_rl.loader.exec_module(cls.rl)
        finally:
            for name in list(deps) + ['app', 'app.providers', 'app.providers.coolems_client',
                                      'app.providers.coolems_client.errors', 'client_config',
                                      'utils.history_manager', 'utils.history_trimmer',
                                      'utils.token_counter', 'utils']:
                if saved_path.get(name) is not None:
                    sys.modules[name] = saved_path[name]
                else:
                    sys.modules.pop(name, None)
            sys.modules.pop(pkg, None)

    async def _run_twice(self, executor_result):
        """Execute the same tool call twice through the real loop function."""
        class FakeExecutor:
            async def execute(self, **kwargs):
                return executor_result

        config = type('C', (), {'ollama_tools': [
            {"function": {"name": "read_file", "parameters": {}}}],
            'websocket': None})()
        messages = []
        tc = {"id": "call_1", "type": "function",
              "function": {"name": "read_file", "arguments": '{"filename": "a.txt"}'}}
        guard = LoopGuard()   # ONE guard across both calls - as run_react_loop does
        await self.rl._execute_single_tool_call(tc, FakeExecutor(), config, messages, [], guard)
        await self.rl._execute_single_tool_call(tc, FakeExecutor(), config, messages, [], guard)
        return messages

    async def test_duplicate_success_result_becomes_stub(self):
        msgs = await self._run_twice("file content here")
        self.assertEqual(len(msgs), 2)                       # contract: one tool msg per call
        self.assertEqual(msgs[0]["content"], "file content here")
        self.assertEqual(msgs[1]["content"], LoopGuard.STUB)
        for m in msgs:                                       # pairing stays valid
            self.assertEqual(m["role"], "tool")
            self.assertEqual(m["tool_call_id"], "call_1")

    async def test_distinct_results_both_kept_full(self):
        class FakeExecutor:
            calls = 0
            async def execute(self, **kwargs):
                FakeExecutor.calls += 1
                return f"listing v{FakeExecutor.calls}"

        config = type('C', (), {'ollama_tools': [
            {"function": {"name": "list_files", "parameters": {}}}],
            'websocket': None})()
        messages = []
        tc = {"id": "c", "function": {"name": "list_files", "arguments": "{}"}}
        guard = LoopGuard()   # ONE shared guard - distinct results must both stay full
        await self.rl._execute_single_tool_call(tc, FakeExecutor(), config, messages, [], guard)
        await self.rl._execute_single_tool_call(tc, FakeExecutor(), config, messages, [], guard)
        self.assertEqual([m["content"] for m in messages], ["listing v1", "listing v2"])

    async def test_broken_json_repeat_detected_and_no_cross_namespace_collision(self):
        """The repair-divergence fix: a truncated payload that fails repair every time
        must still be flagged on repeat (raw-text path), while the repaired namespace
        never collides with it."""
        class FailExecutor:
            async def execute(self, **kwargs):
                raise RuntimeError("should not run")

        config = type('C', (), {'ollama_tools': [], 'websocket': None})()
        messages = []
        guard = LoopGuard()
        broken_tc = {"id": "bj", "function": {"name": "read_file",
                                              "arguments": '{"code": "abc'}}  # unrepairable truncation
        await self.rl._execute_single_tool_call(broken_tc, FailExecutor(), config, messages, [], guard)
        await self.rl._execute_single_tool_call(broken_tc, FailExecutor(), config, messages, [], guard)
        self.assertIn("parsing failed", messages[0]["content"])   # first gets real error
        self.assertEqual(messages[1]["content"], LoopGuard.STUB)  # identical repeat -> stub

        # Cross-namespace check: a repaired=True entry must NOT collide with the raw-text
        # signature of the equivalent payload - they live in separate namespaces.
        g2 = LoopGuard()
        g2.check('f', {'a': 1}, 'res', repaired=True)             # repair namespace entry
        self.assertFalse(g2.check('f', {'a': 1}, 'res'))          # same data, normal namespace -> no false dup
        g3 = LoopGuard()
        g3.check('f', {'a': 1}, 'res', repaired=True)
        self.assertTrue(g3.check('f', {'a': 1}, 'res', repaired=True))  # repaired vs repaired -> still detected


class RequestToolsGuardTests(unittest.IsolatedAsyncioTestCase):
    """request_tools / request_tools_categories error paths are loop-guarded too."""

    @classmethod
    def setUpClass(cls):
        cls.rl = ReactLoopIntegrationTests.rl

    async def test_request_tools_bad_names_repeat_gets_stub(self):
        messages = []
        guard = LoopGuard()
        bad_tc = {"id": "rt1", "function": {"name": "request_tools", "arguments": '{"names": []}'}}
        config = type('C', (), {'ollama_tools': [], 'websocket': None})()
        await self.rl._handle_request_tools_call(bad_tc, config, messages, guard)
        await self.rl._handle_request_tools_call(bad_tc, config, messages, guard)
        self.assertIn("invalid args", messages[0]["content"])       # first gets the real error
        self.assertEqual(messages[1]["content"], LoopGuard.STUB)    # repeat -> stub
        self.assertTrue(guard.suppressed_this_batch)                # and it steers the model

    async def test_request_tools_unavailable_repeat_gets_stub(self):
        messages = []
        guard = LoopGuard()
        good_tc = {"id": "rt2", "function": {"name": "request_tools", "arguments": '{"names": ["file_tools"]}'}}
        config = type('C', (), {'ollama_tools': [], 'tool_orchestrator': None, 'websocket': None})()
        await self.rl._handle_request_tools_call(good_tc, config, messages, guard)
        await self.rl._handle_request_tools_call(good_tc, config, messages, guard)
        self.assertIn("unavailable", messages[0]["content"])
        self.assertEqual(messages[1]["content"], LoopGuard.STUB)

    async def test_categories_catalog_repeat_gets_stub(self):
        class FakeOrch:
            def get_tool_catalog(self):
                return "edit_tools\nexec_tools"
        messages = []
        guard = LoopGuard()
        cat_tc = {"id": "rc1", "function": {"name": "request_tools_categories", "arguments": "{}"}}
        config = type('C', (), {'tool_orchestrator': FakeOrch(), 'websocket': None})()
        await self.rl._handle_request_tools_categories_call(cat_tc, config, messages, guard)
        await self.rl._handle_request_tools_categories_call(cat_tc, config, messages, guard)
        self.assertEqual(messages[0]["content"], "edit_tools\nexec_tools")
        self.assertEqual(messages[1]["content"], LoopGuard.STUB)


class LoopGuardTests(unittest.TestCase):
    def test_identical_call_twice_is_flagged(self):
        g = LoopGuard()
        self.assertFalse(g.check('read_file', '{"filename": "a.txt"}', 'content A'))
        self.assertTrue(g.check('read_file', '{"filename": "a.txt"}', 'content A'))
        self.assertTrue(g.suppressed_this_batch)

    def test_different_args_same_tool_not_flagged(self):
        g = LoopGuard()
        self.assertFalse(g.check('read_file', '{"filename": "a.txt"}', 'A'))
        self.assertFalse(g.check('read_file', '{"filename": "b.txt"}', 'B'))

    def test_same_call_different_result_not_flagged(self):
        g = LoopGuard()
        self.assertFalse(g.check('list_files', '{}', 'listing v1'))
        self.assertFalse(g.check('list_files', '{}', 'listing v2'))

    def test_alternating_ab_a_b_flags_duplicates(self):
        g = LoopGuard()
        self.assertFalse(g.check('t', '{"i": 1}', 'r1'))   # A
        self.assertFalse(g.check('t', '{"i": 2}', 'r2'))   # B
        self.assertTrue(g.check('t', '{"i": 1}', 'r1'))    # A again -> dup
        self.assertTrue(g.check('t', '{"i": 2}', 'r2'))    # B again -> dup

    def test_outside_window_not_flagged(self):
        g = LoopGuard()
        self.assertFalse(g.check('t', '{"i": 1}', 'r1'))   # pos 1
        g.check('x', '{}', 'rx')                           # pos 2
        g.check('y', '{}', 'ry')                           # pos 3 -> pos 1 out of window
        self.assertFalse(g.check('t', '{"i": 1}', 'r1'))

    def test_argument_key_order_does_not_matter(self):
        g = LoopGuard()
        self.assertFalse(g.check('f', '{"a": 1, "b": 2}', 'same result'))
        self.assertTrue(g.check('f', '{"b": 2, "a": 1}', 'same result'))

    def test_dict_and_string_args_equivalent(self):
        g = LoopGuard()
        self.assertFalse(g.check('f', {'path': '.'}, 'res'))
        self.assertTrue(g.check('f', '{"path": "."}', 'res'))

    def test_unparseable_args_equivalent_across_path_types(self):
        # The signature inconsistency fix: raw-string call sites and parsed-dict call
        # sites must fingerprint identically even when JSON parsing fails. A broken
        # string with whitespace vs its stripped form normalizes to the SAME text,
        # so a repeat arriving through either path type is still flagged as duplicate.
        g = LoopGuard()
        self.assertFalse(g.check('f', '{"broken": ', 'err'))          # raw string site
        self.assertTrue(g.check('f', ' {"broken": ', 'err'))          # padded variant -> same norm
        self.assertFalse(g.check('g', '{"ok": 1}', 'r'))              # parseable string
        self.assertTrue(g.check('g', {'ok': 1}, 'r'))                 # parsed dict -> equivalent

    def test_flag_cleared_by_fresh_progress_not_by_loop(self):
        # The notice cooldown lives here: duplicates keep the flag sticky within a burst
        # (one steer per burst), and any non-duplicate call clears it so genuine progress
        # re-arms a later duplicate for another notice.
        g = LoopGuard()
        g.check('t', '{}', 'r')
        g.check('t', '{}', 'r')          # dup -> flag on
        self.assertTrue(g.suppressed_this_batch)
        g.check('t', '{}', 'r')          # dup again -> still on (no extra steer needed)
        self.assertTrue(g.suppressed_this_batch)
        g.check('other', '{}', 'ro')     # fresh progress -> cleared
        self.assertFalse(g.suppressed_this_batch)
        g.check('t', '{}', 'r')          # new duplicate after progress -> flagged again
        self.assertTrue(g.suppressed_this_batch)

    def test_unserializable_args_compared_as_text(self):
        # Args whose json.dumps raises TypeError (an unserializable object) must fall
        # back to str() - _signature catches broadly so fingerprinting can never break
        # tool execution. Identical repeats are still detected through that fallback.
        class Unserializable:
            pass
        obj = Unserializable()
        self.assertFalse(LoopGuard().check('f', [obj], 'res'))   # list containing bad object
        g2 = LoopGuard()
        g2.check('f', [obj], 'res')
        self.assertTrue(g2.check('f', [obj], 'res'))             # identical repeat -> dup

    def test_circular_ref_args_do_not_raise(self):
        # Circular refs make json.dumps raise ValueError - also caught by the broad
        # except, proving it covers more than just TypeError.
        circ = {}
        circ['self'] = circ
        g = LoopGuard()
        self.assertFalse(g.check('f', circ, 'res'))              # no exception escapes
        g.check('other', '{}', 'ro')                             # fresh progress
        self.assertTrue(g.check('f', circ, 'res'))               # same dict object -> dup via str()

    def test_none_result_hashed_stably(self):
        # result_text may be None/objects; str() + utf-8 replace keeps hashing total.
        g = LoopGuard()
        self.assertFalse(g.check('t', '{}', None))
        self.assertTrue(g.check('t', '{}', None))                # None == None -> dup
        self.assertFalse(g.check('t', '{"a": 1}', "None"))       # different args anyway


if __name__ == '__main__':
    unittest.main()