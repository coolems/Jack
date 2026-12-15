"""A failed provider call inside an agentic turn must NOT restart the whole turn.

The regression this pins: generation_task wrapped the ENTIRE agentic turn (the whole ReAct
loop, tool calls included) in retry_with_backoff. Any provider error - and even the loop's
own "model returned no answer" sentinel - therefore restarted the turn from scratch, up to
60 times, throwing away every tool result already produced and re-running side effects.
The agentic loop already retries its provider call in place (call_provider_with_retry /
resume_after_backend_outage), so the turn-level retry belongs to the single-call normal
mode only.

``generation_task.py`` pulls the heavy CLIENT graph, so the turn wiring is read from its
AST; ``retry.py`` is dependency-free and is exercised directly.
"""

import ast
import asyncio
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN_TASK = ROOT / "CLIENT" / "app" / "chat_bus" / "generation_task.py"
LOOP = ROOT / "CLIENT" / "logic" / "react_loop" / "loop.py"
RETRY = ROOT / "CLIENT" / "utils" / "retry.py"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _parents(tree: ast.AST) -> dict:
    """child node -> parent node (for branch checks)."""
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _called_name(call: ast.AST) -> str:
    if isinstance(call, ast.Call):
        f = call.func
        if isinstance(f, ast.Name):
            return f.id
        if isinstance(f, ast.Attribute):
            return f.attr
    return ""


def _target_names(target: ast.AST) -> set:
    """Names bound by one assignment target (unwraps tuple/list targets)."""
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names = set()
        for elt in target.elts:
            names |= _target_names(elt)
        return names
    return set()


def _agent_mode_branch(tree: ast.Module):
    """The `if agent_mode:` node in run_generation_turn (the turn dispatch branch)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "agent_mode":
            if node.orelse:
                return node
    return None


def _branch_of(node: ast.AST, if_node: ast.If, parents: dict) -> str | None:
    """'body' | 'orelse' | None - which side of *if_node* the node sits in."""
    cur = node
    while cur in parents:
        parent = parents[cur]
        if parent is if_node:
            return "body" if cur in if_node.body else "orelse"
        cur = parent
    return None


class TurnRetryWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = _tree(GEN_TASK)
        cls.parents = _parents(cls.tree)

    def test_retry_with_backoff_wraps_only_the_normal_mode_branch(self):
        calls = [n for n in ast.walk(self.tree) if _called_name(n) == "retry_with_backoff"]
        self.assertEqual(len(calls), 1, "retry_with_backoff must be called exactly once (normal mode)")
        branch = _agent_mode_branch(self.tree)
        self.assertIsNotNone(branch, "the `if agent_mode:` dispatch branch must exist")
        self.assertEqual(_branch_of(calls[0], branch, self.parents), "orelse",
                         "retry_with_backoff must wrap only the normal-mode dispatch")

    def test_agentic_branch_does_not_retry_the_turn(self):
        branch = _agent_mode_branch(self.tree)
        self.assertIsNotNone(branch)
        body_nodes = [n for n in ast.walk(branch)
                      if n is not branch and _branch_of(n, branch, self.parents) == "body"]
        for node in body_nodes:
            self.assertNotEqual(_called_name(node), "retry_with_backoff")
        # The agentic dispatch error becomes the failed result instead of escaping to a retry.
        handlers = [n for n in body_nodes if isinstance(n, ast.ExceptHandler)]
        self.assertTrue(handlers, "the agentic dispatch must capture its error as a failed result")
        assigns = [n for n in body_nodes if isinstance(n, ast.Assign)
                   and any("succeeded" in _target_names(t) for t in n.targets)]
        self.assertTrue(assigns, "the agentic error must set (final_response, succeeded)")


class EmptyAnswerSentinelTests(unittest.TestCase):
    def test_empty_answer_is_not_raised_as_a_connection_error(self):
        tree = _tree(LOOP)
        raises = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                consts = [a.value for a in node.exc.args if isinstance(a, ast.Constant)
                          and isinstance(a.value, str)]
                if any("returned no answer" in c for c in consts):
                    raises.append(node.exc.func.id if isinstance(node.exc.func, ast.Name) else "")
        self.assertEqual(raises, ["RuntimeError"],
                         "the empty-answer sentinel must not be a ConnectionError")


class RetryContractTests(unittest.TestCase):
    """retry_with_backoff retries connection failures, never arbitrary RuntimeErrors."""

    @staticmethod
    def _load_retry():
        spec = importlib.util.spec_from_file_location("retry_under_test", RETRY)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_runtime_error_is_not_retried(self):
        mod = self._load_retry()
        calls = {"n": 0}

        async def _fn():
            calls["n"] += 1
            raise RuntimeError("Model returned no answer or tool calls. Check backend logs.")

        result, ok = asyncio.run(mod.retry_with_backoff(
            func=_fn, websocket=None, stop_event=None, provider_name="test"))
        self.assertFalse(ok)
        self.assertEqual(calls["n"], 1, "a RuntimeError must be returned after ONE call")
        self.assertIsInstance(result, RuntimeError)

    def test_connection_error_is_retried(self):
        mod = self._load_retry()
        calls = {"n": 0}

        async def _fn():
            calls["n"] += 1
            raise ConnectionError("connection dropped")

        result, ok = asyncio.run(mod.retry_with_backoff(
            func=_fn, websocket=None, stop_event=None, provider_name="test",
            max_retries=2, retry_delay=0))
        self.assertFalse(ok)
        self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
