"""Tool schemas are paid for ONCE: natively, not again as text.

Two duplications were removed:
  H5  ``request_tools_categories`` returned the exact category index that is already
      appended to the system prompt (agentic.py -> get_tool_catalog()), so every turn
      paid a provider round-trip to fetch text the model already had.
  H4  ``request_tools`` pasted the full JSON schema text of every loaded tool into its
      tool result, on top of the native ``tools`` payload that already carries it for
      the rest of the run.

These tests pin the single-source contract: base schema = request_tools only, the
request_tools result is a short confirmation, and nothing refers to the removed tool.
"""

import asyncio
import json
import unittest
from types import SimpleNamespace

from _client_imports import client_import_root

from pathlib import Path

with client_import_root():
    from logic.react_loop import tools_control
    from tools.remote_tools import orchestrator as orch_mod
    from tools.remote_tools.orchestrator import (
        REQUEST_TOOLS_DEFINITION,
        RemoteToolOrchestrator,
    )


def _def(name: str, desc: str = "") -> dict:
    return {"type": "function", "function": {
        "name": name, "description": desc or f"{name} tool",
        "parameters": {"type": "object", "properties": {
            "filename": {"type": "string", "description": "Bare name"}},
            "required": ["filename"]}}}


class BaseSchemaTests(unittest.TestCase):
    def test_base_schema_is_request_tools_only(self):
        async def scenario():
            orch = RemoteToolOrchestrator()
            orch._initialized = True
            return await orch.base_tools()

        base = asyncio.run(scenario())
        self.assertEqual([d["function"]["name"] for d in base], ["request_tools"])
        self.assertNotIn("request_tools_categories", json.dumps(base))

    def test_inject_tools_never_adds_the_categories_tool(self):
        async def scenario():
            orch = RemoteToolOrchestrator()
            orch._initialized = True
            orch.local_definitions = self._empty_local
            defs = [
                {"definition": _def("read_file")},
                {"definition": _def("grep")},
                {"definition": _def("write_file")},
            ]
            orch._cache.set_definitions(defs, ["read_file", "grep", "write_file"])
            orch._cache.set_categories({"read_file": "file_tools", "grep": "search_tools",
                                        "write_file": "file_tools"})
            base = await orch.base_tools()
            grown = await orch.inject_tools(base, ["file_tools"])
            return grown

        grown = asyncio.run(scenario())
        names = {d["function"]["name"] for d in grown}
        self.assertTrue({"read_file", "write_file", "request_tools"} <= names)
        self.assertNotIn("grep", names)
        self.assertNotIn("request_tools_categories", names)

    @staticmethod
    async def _empty_local(api_key=None):
        return []


class RequestToolsResultTests(unittest.TestCase):
    def _run(self, names):
        async def inject(current, requested, api_key=None):
            out = list(current)
            known = {d["function"]["name"] for d in out}
            for r in requested:
                if r == "file_tools":
                    for d in (_def("read_file"), _def("write_file")):
                        if d["function"]["name"] not in known:
                            out.append(d)
            return out

        orch = SimpleNamespace(inject_tools=inject)
        config = SimpleNamespace(tool_orchestrator=orch, ollama_tools=[REQUEST_TOOLS_DEFINITION])
        messages = []
        tc = {"id": "c1", "function": {"name": "request_tools",
                                       "arguments": json.dumps({"names": names})}}
        schema = asyncio.run(tools_control._handle_request_tools_call(tc, config, messages))
        return schema, config, messages

    def test_result_is_a_short_confirmation_without_pasted_schemas(self):
        schema, config, messages = self._run(["file_tools"])
        self.assertEqual({d["function"]["name"] for d in schema},
                         {"request_tools", "read_file", "write_file"})
        self.assertEqual({d["function"]["name"] for d in config.ollama_tools},
                         {"request_tools", "read_file", "write_file"})
        self.assertEqual(len(messages), 1)
        content = messages[0]["content"]
        self.assertEqual(messages[0]["role"], "tool")
        self.assertEqual(messages[0]["tool_call_id"], "c1")
        self.assertIn("Loaded 2 tool(s)", content)
        self.assertIn("read_file", content)
        # None of the schema text is pasted back: the native tools payload carries it.
        for leaked in ("### ", "Parameters:", "filename [string]", '"type": "object"'):
            self.assertNotIn(leaked, content)

    def test_unknown_names_point_to_the_prompt_category_index(self):
        _, _, messages = self._run(["not_a_tool"])
        content = messages[0]["content"]
        self.assertIn("Unknown names", content)
        self.assertIn("category index in your prompt", content)
        self.assertNotIn("request_tools_categories", content)


class SingleSourceWordingTests(unittest.TestCase):
    def test_request_tools_description_has_no_dangling_tool_reference(self):
        desc = REQUEST_TOOLS_DEFINITION["function"]["description"]
        self.assertNotIn("request_tools_categories", desc)
        self.assertIn("category index", desc)

    def test_catalog_and_hints_do_not_mention_the_removed_tool(self):
        orch = RemoteToolOrchestrator()
        orch._cache.set_category_index("## file_tools\n- read_file — Reads a file")
        catalog = orch.get_tool_catalog()
        self.assertIn("read_file", catalog)
        self.assertNotIn("request_tools_categories", catalog)

    def test_schemas_text_helper_is_gone(self):
        self.assertFalse(hasattr(orch_mod, "schemas_text"))
        self.assertFalse(hasattr(tools_control, "_handle_request_tools_categories_call"))

    def test_system_prompt_carries_the_single_catalog_copy(self):
        path = Path(__file__).resolve().parents[1] / "CLIENT" / "logic" / "agentic.py"
        agentic = path.read_text(encoding="utf-8")
        self.assertIn("_orch.get_tool_catalog()", agentic)
        self.assertIn('agent_system += "\\n\\n" + _catalog', agentic)
        self.assertNotIn("request_tools_categories_call", agentic)


if __name__ == "__main__":
    unittest.main()
