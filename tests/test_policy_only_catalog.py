"""Phase 5 — the SERVER ships policy only; the CLIENT builds its catalog from local disk.

Pins the whole contract end to end:
  * tools_response policy -> the catalog contains EXACTLY the listed tools;
  * an empty allowed_tools list yields zero tools (chat-only profile), not an error;
  * unknown names are ignored (warning only);
  * role + python_exec_blocked_libs reach the injected tool config constants;
  * get_ollama_tools offers only the allowed builtin tools;
  * the SERVER handler emits policy only (no definitions / code / DNA / prompt fields)
    and refuses a profile with no explicit allowed_tools list;
  * AuthGateway denies a profile without an explicit list; [] is valid.
"""

import asyncio
import json
import unittest

from _client_imports import client_import_root


def _names(defs):
    return sorted(d.get("definition", d)["function"]["name"] for d in defs)


def _install(payload):
    """Run install_from_response inside the CLIENT import root; return the orchestrator."""
    with client_import_root():
        from tools.remote_tools.orchestrator import RemoteToolOrchestrator
        orch = RemoteToolOrchestrator()
        count = orch.install_from_response(payload)
        return orch, count


class LocalCatalogFromPolicyTests(unittest.TestCase):
    def test_catalog_is_exactly_the_allowed_tools(self):
        orch, count = _install({
            "allowed_tools": ["read_file", "grep"],
            "role": "coder", "python_exec_blocked_libs": None,
        })
        self.assertEqual(count, 2)
        self.assertEqual(_names(orch._cache.get_definitions()), ["grep", "read_file"])
        self.assertEqual(orch._cache.get_allowed_tools(), ["grep", "read_file"])
        # categories + discovery index only describe the allowed tools
        cats = orch._cache.get_categories()
        self.assertEqual(set(cats), {"read_file", "grep"})
        index = orch._cache.get_category_index()
        self.assertIn("read_file", index)
        self.assertNotIn("write_file", index)

    def test_empty_allowed_list_hides_every_builtin_tool(self):
        orch, count = _install({"allowed_tools": [], "role": "guest"})
        self.assertEqual(count, 0)
        self.assertEqual(orch._cache.get_definitions(), [])
        self.assertEqual(orch._cache.get_allowed_tools(), [])
        self.assertEqual(orch._cache.get_category_index(), "")

    def test_missing_allowed_list_installs_nothing(self):
        orch, count = _install({"role": "coder"})
        self.assertEqual(count, 0)
        self.assertEqual(orch._cache.get_definitions(), [])

    def test_unknown_names_are_ignored(self):
        orch, count = _install({"allowed_tools": ["read_file", "no_such_tool"], "role": "coder"})
        self.assertEqual(count, 1)
        self.assertEqual(_names(orch._cache.get_definitions()), ["read_file"])

    def test_role_and_blocked_libs_reach_the_tool_constants(self):
        orch, _ = _install({
            "allowed_tools": ["python_exec"], "role": "coder",
            "python_exec_blocked_libs": ["os", "subprocess"],
        })
        self.assertEqual(orch._config_constants["CURRENT_USER_ROLE"], "coder")
        self.assertEqual(orch._config_constants["PYTHON_EXEC_BLOCKED_LIBS"], ["os", "subprocess"])

    def test_get_ollama_tools_offers_only_allowed_builtins(self):
        with client_import_root():
            from tools.remote_tools.orchestrator import RemoteToolOrchestrator
            orch = RemoteToolOrchestrator()
            orch.install_from_response({"allowed_tools": ["read_file"], "role": "coder"})

            async def scenario():
                return await orch.get_ollama_tools()

            names = {d["function"]["name"] for d in asyncio.run(scenario())}
        self.assertIn("read_file", names)
        self.assertNotIn("grep", names)
        self.assertNotIn("python_exec", names)


class _Collector:
    """Minimal WebSocket stand-in: collects the JSON frames the handler sends."""

    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(json.loads(text))


class ServerPolicyOnlyTests(unittest.TestCase):
    def _ws(self):
        return _Collector()

    def test_tools_response_is_policy_only(self):
        from app.providers.coolems.direct_ws.tools_request_handler import _handle_tools_request
        ws = self._ws()
        user = {"role": "coder", "allowed_tools": ["read_file"], "python_exec_blocked_libs": None}
        asyncio.run(_handle_tools_request(ws, user, None))
        self.assertEqual(len(ws.sent), 1)
        frame = ws.sent[0]
        self.assertEqual(set(frame), {"type", "allowed_tools", "role", "python_exec_blocked_libs"})
        self.assertEqual(frame["type"], "tools_response")
        self.assertEqual(frame["allowed_tools"], ["read_file"])
        for banned in ("definitions", "shared_sources", "framework_sources", "shared_hashes",
                       "config_constants", "dna_data", "system_prompt", "chat_prompt", "source_code"):
            self.assertNotIn(banned, frame)

    def test_missing_allowed_list_is_refused(self):
        from app.providers.coolems.direct_ws.tools_request_handler import _handle_tools_request
        ws = self._ws()
        asyncio.run(_handle_tools_request(ws, {"role": "coder"}, None))
        frame = ws.sent[0]
        self.assertIn("error", frame)
        self.assertNotIn("allowed_tools", frame)


class AuthExplicitAllowedToolsTests(unittest.TestCase):
    def _gateway(self, profile):
        from app.auth_gateway.auth_core import AuthGateway
        gw = AuthGateway.__new__(AuthGateway)
        gw._api_keys_db = [{"key": "K1", "email": "a@b.c", "role": "coder", "is_active": True}]
        gw._profiles_db = {"coder": profile}
        gw._should_reload = lambda: False
        return gw

    def _profile(self, **extra):
        base = {"max_parallel_slots": 1, "allowed_models": None}
        base.update(extra)
        return base

    def test_profile_without_allowed_tools_is_denied(self):
        self.assertIsNone(self._gateway(self._profile()).authenticate("K1"))
        self.assertIsNone(self._gateway(self._profile(allowed_tools=None)).authenticate("K1"))
        self.assertIsNone(self._gateway(self._profile(allowed_tools="read_file")).authenticate("K1"))

    def test_explicit_empty_list_is_valid(self):
        info = self._gateway(self._profile(allowed_tools=[])).authenticate("K1")
        self.assertIsNotNone(info)
        self.assertEqual(info["allowed_tools"], [])

    def test_explicit_list_is_trimmed_and_kept(self):
        info = self._gateway(self._profile(allowed_tools=[" read_file ", "grep"])).authenticate("K1")
        self.assertEqual(info["allowed_tools"], ["read_file", "grep"])


if __name__ == "__main__":
    unittest.main()
