"""Ownership gate on the conv_id-only agent endpoints.

POST /api/stop/{conv_id}, POST /api/exec-approval/{conv_id}/{request_id},
POST /api/question/{conv_id}/{request_id} and GET /api/runtime/{conv_id} take a workspace
id from the path and drive that workspace's live session (stop a turn, answer a consent
card or a question, read its pending cards). Before the gate, any authenticated client
could call them for any workspace. These tests pin that each route calls
app.workspace_access.authorize_workspace BEFORE touching the bus or the channel state.
"""

import asyncio
import sys
from types import ModuleType

import pytest
from fastapi import APIRouter, HTTPException

from _client_imports import load_module

OWN_IP = "10.0.0.7"


class _Req:
    pass


@pytest.fixture
def guard(monkeypatch):
    """Stub guard: records its calls; 'foreign' -> 403, 'unknown' -> 404."""
    calls = []

    def authorize_workspace(conv_id, current_ip, surface="http"):
        calls.append((conv_id, current_ip, surface))
        if conv_id == "foreign":
            raise HTTPException(status_code=403, detail="This workspace belongs to another client")
        if conv_id == "unknown":
            raise HTTPException(status_code=404, detail="Conversation not found")
        return None

    helpers = ModuleType("app.helpers")
    helpers.get_client_ip = lambda request: OWN_IP
    monkeypatch.setitem(sys.modules, "app.helpers", helpers)

    access = ModuleType("app.workspace_access")
    access.authorize_workspace = authorize_workspace
    monkeypatch.setitem(sys.modules, "app.workspace_access", access)
    return calls


def _routes(module):
    router = APIRouter()
    module.register(router, provider=None, model_name="m", api_timeout=1, agent=None, stop_events={})
    return {getattr(r, "path"): r.endpoint for r in router.routes}


def test_python_exec_approval_routes_check_ownership_first(guard):
    mod = load_module("CLIENT/app/routers/agent/python_exec_approval.py", "_agent_routes_guard_1")
    routes = _routes(mod)
    stop = routes["/api/stop/{conv_id}"]
    approval = routes["/api/exec-approval/{conv_id}/{request_id}"]

    with pytest.raises(HTTPException) as err:
        asyncio.run(stop("foreign", _Req()))
    assert err.value.status_code == 403

    with pytest.raises(HTTPException) as err:
        asyncio.run(approval("foreign", "req-1", {"decision": "allow"}, _Req()))
    assert err.value.status_code == 403

    assert guard == [("foreign", OWN_IP, "agent"), ("foreign", OWN_IP, "agent")]


def test_question_and_runtime_routes_check_ownership_first(guard):
    mod = load_module("CLIENT/app/routers/agent/question.py", "_agent_routes_guard_2")
    routes = _routes(mod)
    answer = routes["/api/question/{conv_id}/{request_id}"]
    runtime = routes["/api/runtime/{conv_id}"]

    with pytest.raises(HTTPException) as err:
        asyncio.run(answer("foreign", "req-1", {"answer": "yes"}, _Req()))
    assert err.value.status_code == 403

    with pytest.raises(HTTPException) as err:
        asyncio.run(runtime("foreign", _Req()))
    assert err.value.status_code == 403

    with pytest.raises(HTTPException) as err:
        asyncio.run(runtime("unknown", _Req()))
    assert err.value.status_code == 404

    assert guard == [
        ("foreign", OWN_IP, "agent"),
        ("foreign", OWN_IP, "agent"),
        ("unknown", OWN_IP, "agent"),
    ]
