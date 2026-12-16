"""Static guard: FastAPI route handlers must annotate `request` / `websocket`.

A bare `async def handler(request):` makes FastAPI treat `request` as a required QUERY
parameter, so the route answers 422 before its body runs (the bug that made
/api/shutdown-all and /api/client/update/start unusable). The annotation
(`request: Request`) is what makes FastAPI inject the Starlette object instead.

AST only - the CLIENT tree is never imported, so this runs under either interpreter.
"""
import ast
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CLIENT = REPO / "CLIENT"

_SKIP_DIRS = {"venv", "webview_data", "logs", ".temp", "__pycache__", "node_modules", "runtimes"}
_ROUTE_ATTRS = {"get", "post", "put", "patch", "delete", "head", "options",
                "websocket", "api_route"}
_ROUTE_NAMES = {"api_route", "websocket_route"}
_INJECTED = ("request", "websocket")


def _is_route_handler(node) -> bool:
    """True when *node* is decorated as a FastAPI route (app.get / router.post / ...)."""
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr in _ROUTE_ATTRS:
            return True
        if isinstance(target, ast.Name) and target.id in _ROUTE_NAMES:
            return True
    return False


def _unannotated_injected(func):
    """Parameters named request/websocket that have no annotation."""
    args = func.args
    positional = list(getattr(args, "posonlyargs", [])) + list(args.args)
    return [a for a in positional + list(args.kwonlyargs) if a.arg in _INJECTED and a.annotation is None]


def _offenders_in_tree(tree, label=""):
    """(offender labels, number of route handlers seen) for one parsed module."""
    found = []
    seen = 0
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not _is_route_handler(node):
            continue
        seen += 1
        for param in _unannotated_injected(node):
            found.append(f"{label}:{node.lineno} {node.name}({param.arg})")
    return found, seen


def _client_python_files():
    out = []
    for dirpath, dirnames, filenames in os.walk(CLIENT):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        out.extend(Path(dirpath) / name for name in filenames if name.endswith(".py"))
    return sorted(out)


def test_route_handlers_annotate_request_and_websocket():
    offenders = []
    scanned_routes = 0
    for path in _client_python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        found, seen = _offenders_in_tree(tree, str(path.relative_to(REPO)))
        offenders.extend(found)
        scanned_routes += seen
    assert scanned_routes > 0, "no FastAPI route handlers found - the scan is looking at the wrong tree"
    assert not offenders, (
        "FastAPI route handler parameter(s) named request/websocket without an annotation "
        "(FastAPI turns them into required QUERY params -> 422):\n  " + "\n  ".join(offenders)
    )


def test_detector_flags_bare_request_and_accepts_the_annotation():
    bare, _ = _offenders_in_tree(ast.parse("@app.post('/x')\nasync def h(request):\n    pass\n"))
    annotated, _ = _offenders_in_tree(ast.parse("@app.post('/x')\nasync def h(request: Request):\n    pass\n"))
    no_args, _ = _offenders_in_tree(ast.parse("@router.websocket('/ws')\nasync def h(websocket: WebSocket):\n    pass\n"))
    bare_ws, _ = _offenders_in_tree(ast.parse("@app.websocket('/ws')\nasync def h(websocket):\n    pass\n"))
    assert len(bare) == 1 and "h(request)" in bare[0]
    assert annotated == []
    assert no_args == []
    assert len(bare_ws) == 1
