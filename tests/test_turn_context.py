"""Task 11 (M7): AgentTurnContext owns per-turn state; parallel runs are isolated.

Covers:
- attachment registry is a ContextVar (two concurrent tasks never see each other's images);
- working-root scope nests and restores the parent instead of clearing it;
- context-window override is task-local (stats of one turn cannot rewrite another turn);
- tool schema is turn-private (request_tools growth never mutates the shared config seed);
- ToolExecutor derives its turn I/O defaults from the context;
- run_react_loop exposes a structured RunOutcome while keeping the default str return.
"""

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]

# tools.utils is the CLIENT's shared utils module (CLIENT/tools/builtin/utils.py), installed
# into sys.modules as 'tools.utils' by the loader at runtime. Load the same file under that
# name here so the ContextVar objects match the ones client code resolves.
import importlib.util as _ilu  # noqa: E402
import sys as _sys  # noqa: E402
import types as _types  # noqa: E402

if "tools" not in _sys.modules:
    _pkg = _types.ModuleType("tools")
    _pkg.__path__ = [str(ROOT / "CLIENT" / "tools" / "builtin")]
    _sys.modules["tools"] = _pkg
_spec = _ilu.spec_from_file_location("tools.utils", ROOT / "CLIENT" / "tools" / "builtin" / "utils.py")
_mod = _ilu.module_from_spec(_spec)
_sys.modules["tools.utils"] = _mod
_spec.loader.exec_module(_mod)

from tools.utils import (  # noqa: E402
    get_current_turn_attachments,
    get_published_working_root,
    reset_working_root_scope,
    set_current_turn_attachments,
    set_current_working_root,
    working_root_scope,
)


class AttachmentContextVarTests(unittest.TestCase):
    def test_concurrent_turns_have_isolated_attachments(self):
        async def worker(tag):
            b64 = (tag.upper() * 120)
            set_current_turn_attachments([b64], [f"/files/{tag}.png"])
            await asyncio.sleep(0.02)
            return get_current_turn_attachments()

        async def scenario():
            a, b = await asyncio.gather(worker("a"), worker("b"))
            return a, b, get_current_turn_attachments()

        a, b, parent = asyncio.run(scenario())
        self.assertEqual(list(a), ["a.png"])
        self.assertEqual(list(b), ["b.png"])
        self.assertTrue(a["a.png"].startswith("AAAA"))
        self.assertTrue(b["b.png"].startswith("BBBB"))
        self.assertEqual(parent, {}, "task-local registries must not leak into the caller")

    def test_working_root_scope_restores_parent_instead_of_clearing(self):
        parent = str(ROOT / ".temp")
        child = str(ROOT / ".temp" / "plans")
        set_current_working_root(parent)
        try:
            token = working_root_scope(child)
            self.assertEqual(get_published_working_root(), child)
            reset_working_root_scope(token)
            self.assertEqual(get_published_working_root(), parent)
        finally:
            set_current_working_root(None)


class ContextWindowScopeTests(unittest.TestCase):
    def test_two_turns_do_not_rewrite_each_others_override(self):
        with client_import_root():
            import client_config.config as cfg
            old = cfg.CONTEXT_WINDOW_TOKENS
            cfg.CONTEXT_WINDOW_TOKENS = 8192
            try:
                async def updater():
                    token = cfg.context_window_scope(1000)
                    try:
                        cfg.set_context_window(1500, "test stats A")
                        await asyncio.sleep(0.03)
                        return cfg.get_context_window(), cfg.max_history_tokens()
                    finally:
                        cfg.reset_context_window_scope(token)

                async def observer():
                    token = cfg.context_window_scope(2000)
                    try:
                        await asyncio.sleep(0.01)  # A updates the global during this sleep
                        return cfg.get_context_window(), cfg.max_history_tokens()
                    finally:
                        cfg.reset_context_window_scope(token)

                async def scenario():
                    return await asyncio.gather(updater(), observer())

                (a_now, a_hist), (b_now, b_hist) = asyncio.run(scenario())
                self.assertEqual(a_now, 1500)
                self.assertEqual(b_now, 2000, "turn A's stats must not rewrite turn B's window")
                self.assertEqual(a_hist, int(1500 * cfg.HISTORY_CONTEXT_FRACTION))
                self.assertEqual(b_hist, int(2000 * cfg.HISTORY_CONTEXT_FRACTION))
                # The last serving window is recorded for FUTURE turns / the status endpoint.
                self.assertEqual(cfg.CONTEXT_WINDOW_TOKENS, 1500)
            finally:
                cfg.CONTEXT_WINDOW_TOKENS = old

    def test_nested_scopes_restore_previous_override(self):
        with client_import_root():
            import client_config.config as cfg
            t1 = cfg.context_window_scope(4096)
            self.assertEqual(cfg.get_context_window(), 4096)
            t2 = cfg.context_window_scope(2048)
            self.assertEqual(cfg.get_context_window(), 2048)
            cfg.reset_context_window_scope(t2)
            self.assertEqual(cfg.get_context_window(), 4096)
            cfg.reset_context_window_scope(t1)


def _def(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


class AgentContextSchemaTests(unittest.TestCase):
    def test_schema_growth_is_turn_private_not_shared_config_mutation(self):
        with client_import_root():
            from logic.react_loop.turn_context import AgentTurnContext, schema_of, set_schema

            cfg1 = SimpleNamespace(ollama_tools=[_def("a")], conversation_id="c1")
            cfg2 = SimpleNamespace(ollama_tools=[_def("a")], conversation_id="c2")
            ctx1 = AgentTurnContext.from_config(cfg1)
            ctx2 = AgentTurnContext.from_config(cfg2)
            ctx1.bind_config(cfg1)
            ctx2.bind_config(cfg2)

            set_schema(cfg1, [_def("a"), _def("b")])
            self.assertEqual([d["function"]["name"] for d in schema_of(cfg1)], ["a", "b"])
            self.assertEqual([d["function"]["name"] for d in schema_of(cfg2)], ["a"])
            self.assertEqual([d["function"]["name"] for d in cfg1.ollama_tools], ["a"],
                             "the seed config must not be mutated")
            self.assertEqual([d["function"]["name"] for d in ctx1.tool_schema], ["a", "b"])
            self.assertEqual(ctx1.state.tools_for_est, ctx1.tool_schema)

            # Plain config (no context) keeps the historical in-place behaviour.
            plain = SimpleNamespace(ollama_tools=[_def("x")])
            set_schema(plain, [_def("x"), _def("y")])
            self.assertEqual([d["function"]["name"] for d in plain.ollama_tools], ["x", "y"])

    def test_tool_executor_uses_context_defaults(self):
        with client_import_root():
            from logic.react_loop.turn_context import AgentTurnContext
            from logic.tool_executor import ToolExecutor

            rec, timer, chan, sink = object(), object(), object(), object()
            ctx = AgentTurnContext(conversation_id="conv-ctx", cycle=rec,
                                   session_timer=timer, steer_source=chan, sink=sink)
            ex = ToolExecutor(SimpleNamespace(), turn_context=ctx)
            self.assertIs(ex.turn_context, ctx)
            self.assertIs(ex.cycle, rec)
            self.assertIs(ex.session_timer, timer)
            self.assertIs(ex.channel, chan)


class OwnerIpTests(unittest.TestCase):
    def test_explicit_owner_ip_wins_over_the_workspace_row(self):
        """A turn started from a WS connection passes the connection's IP as owner_ip;
        from_config must use it (a legacy workspace row has no owner to copy)."""
        with client_import_root():
            from logic.react_loop.turn_context import AgentTurnContext
            # the import scope evicted the tools.utils alias loaded at module top: put
            # the same module objects back so turn_context's owner_ip_scope resolves here
            _sys.modules.setdefault("tools", _pkg)
            _sys.modules["tools.utils"] = _mod
            from tools.utils import get_current_owner_ip

            cfg = SimpleNamespace(ollama_tools=[], conversation_id=None)
            ctx = AgentTurnContext.from_config(cfg, owner_ip="10.0.0.5")
            self.assertEqual(ctx.owner_ip, "10.0.0.5")
            tokens = ctx.activate()
            try:
                self.assertEqual(get_current_owner_ip(), "10.0.0.5")
            finally:
                ctx.deactivate(tokens)


class RunOutcomeTests(unittest.TestCase):
    def test_loop_returns_structured_outcome_and_keeps_default_str(self):
        with client_import_root():
            import logic.react_loop as react_loop
            from logic.react_loop.turn_context import AgentTurnContext

            saved = (react_loop.max_history_tokens, react_loop.get_context_window,
                     react_loop.call_provider_with_retry)
            answer = "All done.\n\nAgentic AI: TASK DONE"
            stats = SimpleNamespace(prompt_tokens=123, generated_tokens=45,
                                    truncated=False, discarded_tool_calls=False,
                                    context_window=0, calculated_speed=0,
                                    tokens_remaining=0, reasoning_content="")
            calls = []

            async def provider(config, messages, enable_thinking_override=None):
                calls.append(messages)
                return answer, stats

            react_loop.max_history_tokens = lambda: 100_000
            react_loop.get_context_window = lambda: 120_000
            react_loop.call_provider_with_retry = provider
            try:
                def make_config():
                    return SimpleNamespace(
                        provider=None, model="m", websocket=None, stop_event=None,
                        conversation_id="conv-outcome", ollama_tools=[],
                    )

                cfg = make_config()
                ctx = AgentTurnContext.from_config(cfg)
                result = asyncio.run(react_loop.run_react_loop(
                    cfg, [{"role": "system", "content": "s"},
                          {"role": "user", "content": "u", "_protect": True}],
                    None, [], context=ctx, return_result=True,
                ))
                self.assertIsInstance(result, react_loop.RunOutcome)
                self.assertEqual(result.final_response, answer)
                self.assertEqual(result.stop_reason, "done")
                self.assertEqual(result.iterations, 0)
                self.assertEqual(result.usage.provider_calls, 1)
                self.assertEqual(result.usage.prompt_tokens, 123)
                self.assertEqual(result.usage.total_prompt_tokens, 123)
                self.assertEqual(result.usage.generated_tokens, 45)
                self.assertIs(ctx.outcome, result)

                cfg2 = SimpleNamespace(
                    provider=None, model="m", websocket=None, stop_event=None,
                    conversation_id="conv-outcome-2", ollama_tools=[],
                )
                plain = asyncio.run(react_loop.run_react_loop(
                    cfg2, [{"role": "system", "content": "s"},
                           {"role": "user", "content": "u", "_protect": True}],
                    None, [],
                ))
                self.assertIsInstance(plain, str)
                self.assertEqual(plain, answer)
            finally:
                (react_loop.max_history_tokens, react_loop.get_context_window,
                 react_loop.call_provider_with_retry) = saved


if __name__ == "__main__":
    unittest.main()
