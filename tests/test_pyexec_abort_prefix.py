"""Guard: the python_exec abort-result marker stays ONE value everywhere.

The aborted-run marker is a cross-process contract:
  - tools/exec_tools/python_exec.py (_format_aborted) STARTS the aborted result with it;
  - CLIENT/logic/tool_executor.py detects the abort with result_str.startswith(<same>);
  - the SERVER ships it to delivered tools via config_constants (NEEDED_CONSTANTS).

config/config.py is the single source of truth (PYEXEC_ABORT_RESULT_PREFIX), mirrored in
CLIENT/client_config/config.py. This test parses the sources with AST (no imports, no
exec) and fails if any copy drifts - exactly the silent-breakage the constant fixes.
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONST = "PYEXEC_ABORT_RESULT_PREFIX"


def _annotated_constant(path, name):
    """Value of a module-level `NAME: type = value` assignment, or None (AST only)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.iter_child_nodes(tree):
        if (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id == name and node.value is not None):
            return ast.literal_eval(node.value)
    return None


class PyexecAbortPrefixContract(unittest.TestCase):
    def test_server_and_client_config_agree(self):
        server = _annotated_constant(ROOT / "config" / "config.py", CONST)
        client = _annotated_constant(ROOT / "CLIENT" / "client_config" / "config.py", CONST)
        self.assertIsNotNone(server, "missing in config/config.py")
        self.assertEqual(server, client, "config mirror drift: CLIENT/client_config/config.py")

    def test_python_exec_default_fallback_matches(self):
        # _cfg("PYEXEC_ABORT_RESULT_PREFIX", "<default>") - the standalone-load default
        # must equal the config value, or an audit load formats a marker nobody detects.
        src = (ROOT / "tools" / "exec_tools" / "python_exec.py").read_text(encoding="utf-8")
        needle = '_cfg("%s", "' % CONST
        idx = src.find(needle)
        self.assertGreater(idx, -1, "python_exec.py must resolve the prefix via _cfg()")
        default = src[idx + len(needle):src.index('")', idx)]
        server = _annotated_constant(ROOT / "config" / "config.py", CONST)
        self.assertEqual(default, server)

    def test_shipped_to_client_tools(self):
        # extract_config_constants must include the name, or the delivered tool falls
        # back to its default while the CLIENT compares against the config value.
        src = (ROOT / "app" / "providers" / "coolems" / "tool_scanner" /
               "config_constants.py").read_text(encoding="utf-8")
        self.assertIn("'%s'" % CONST, src)

    def test_tool_executor_uses_the_constant(self):
        # No magic string may creep back into the CLIENT detection path.
        src = (ROOT / "CLIENT" / "logic" / "tool_executor.py").read_text(encoding="utf-8")
        self.assertNotIn('startswith("EXECUTION ABORTED', src)
        self.assertIn("startswith(PYEXEC_ABORT_RESULT_PREFIX)", src)


if __name__ == "__main__":
    unittest.main()
