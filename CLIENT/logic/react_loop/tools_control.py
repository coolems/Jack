"""Schema management + request_tools / markup auto-recovery (loop-owned control-flow tools)."""
import json
import logging
from typing import List, Dict, Any, Optional

from ..tool_arguments import input_error

logger = logging.getLogger("COOLEMS.Logic.ReactLoop")


def _schema_by_name(config: Any) -> Dict[str, Dict]:
    """Map tool name -> function def, built ONCE per batch (not once per tool call).

    Hoisted out of the per-tool-call loop: the previous code rebuilt this whole dict for
    every tool in a multi-tool batch (O(tools x calls)). ``request_tools`` can grow
    ``config.ollama_tools`` mid-batch, so callers re-invoke this helper right after that
    intercept to keep later calls in the same batch seeing the grown schema.
    """
    schema: Dict[str, Dict] = {}
    for _d in getattr(config, "ollama_tools", None) or []:
        _func = _d.get("function") if isinstance(_d, dict) else None
        if isinstance(_func, dict) and _func.get("name"):
            schema[_func["name"]] = _func
    return schema


async def _schema_token_cost(config: Any, tools: List[Dict]) -> int:
    """Exact token cost of the tool schema, counted ONCE by the server tokenizer.

    The schema is sent with every provider request, so its cost is real and must be
    reserved in the message/trim budgets. The server counts it exactly (llama.cpp
    /tokenize); a chars/4 estimate is used only when the tokenizer is unavailable
    (deepseek backend / llama down). The caller caches the result in ``est_tools_tokens``
    and re-counts only when ``_refresh_local_tools`` reports a schema change.
    """
    if not tools:
        return 0
    provider = getattr(config, "provider", None)
    tok = getattr(provider, "tokenize", None)
    if callable(tok):
        try:
            exact = await tok(json.dumps(tools), model=getattr(config, "model", None))
            if isinstance(exact, int) and exact >= 0:
                return exact
        except Exception as e:  # pragma: no cover - fallback keeps the budget chain alive
            logger.debug(f"[AGENTIC.DEBUG] react_loop - exact schema count unavailable ({e}); using //4")
    return sum(len(json.dumps(t)) for t in tools) // 4


async def _refresh_local_tools(config: Any) -> Optional[List[Dict]]:
    """Re-merge the CLIENT-LOCAL tool definitions into ``config.ollama_tools``.

    The schema is built ONCE per turn by the websocket handler, so a tool that becomes
    available mid-turn (an MCP server enabled in Settings > MCP and connected afterwards)
    would stay invisible for the rest of the run, and the model would write the call as
    text instead of a native tool call. Only the local seam is rebuilt here - the
    SERVER-delivered definitions are already cached - so this costs no network I/O.

    Returns the new definition list when the tool SET changed, None when it did not (no
    churn, no log line). Never raises - a failed refresh keeps the previous schema.
    """
    orch = getattr(config, "tool_orchestrator", None)
    old = list(getattr(config, "ollama_tools", None) or [])
    if orch is None or not old:
        return None
    try:
        local = await orch.local_definitions(getattr(config, "api_key", None))
    except Exception as e:  # pragma: no cover - defensive; a schema refresh must not break a turn
        logger.debug(f"[AGENTIC.DEBUG] react_loop - tool schema refresh failed (keeping previous): {e}")
        return None

    def _name_of(d: Any) -> str:
        return d.get("function", {}).get("name", "") if isinstance(d, dict) else ""

    def _names(defs: List[Dict]) -> set:
        return {_name_of(d) for d in defs}

    local_names = _names(local)
    # Names owned by a local seam are re-decided every refresh: a local tool that is no
    # longer offered (server disconnected, role changed) must go, not stay as if remote.
    try:
        seam_names = orch.local_tool_names()
    except Exception:
        seam_names = local_names
    old_names = _names(old)
    remote = [d for d in old if _name_of(d) not in seam_names and not _name_of(d).startswith("mcp__")]
    remote_names = _names(remote)
    # GATED (2026-11-20): local tools enter the schema only via request_tools. Refresh
    # (re-decide role) the local tools ALREADY present; never auto-add a brand-new local
    # tool, or category discovery would collapse back to "everything" on iteration 1.
    new = remote + [d for d in local if _name_of(d) in old_names and _name_of(d) not in remote_names]

    new_names = _names(new)
    if {_name_of(d): d for d in new} == {_name_of(d): d for d in old}:
        return None

    logger.info(
        f"[AGENTIC.DEBUG] react_loop - Tool schema REFRESHED mid-turn: {len(old)} -> {len(new)} "
        f"(added: {sorted(new_names - old_names) or 'none'}; "
        f"removed: {sorted(old_names - new_names) or 'none'})"
    )
    config.ollama_tools = new
    return new


def _mcp_instructions_for_tools(config: Any, tool_names: List[str]) -> str:
    """Server usage notes for any MCP tools in *tool_names*, delivered on demand.

    An MCP server's own instructions surface exactly when its tools enter the schema via
    request_tools (or markup auto-recovery), not at every turn's start. Returns '' when
    none of the names belong to an MCP server or the registry is unavailable."""
    names = [n for n in (tool_names or []) if isinstance(n, str) and n.startswith("mcp__")]
    if not names:
        return ""
    try:
        from app.keys import get_key_role
        from tools.local_registry import mcp_instructions
        role = get_key_role() if getattr(config, "api_key", None) else None
        return mcp_instructions(role, tool_names=names)
    except Exception as e:  # pragma: no cover - defensive; a missing note must not break the loop
        logger.debug(f"[AGENTIC.DEBUG] react_loop - on-demand MCP notes unavailable: {e}")
        return ""


async def _handle_request_tools_categories_call(tc: Dict, config: Any, messages: List[Dict]) -> Optional[List[Dict]]:
    """Intercept a request_tools_categories call: return the category index, never dispatch.

    The discovery step of the category-based flow: the model asks which tool categories
    exist, gets the SERVER-shipped category -> tools index as the tool result, and then
    calls request_tools with the category it needs. The schema is unchanged (the two
    control-flow tools are already in it), so None is returned.
    """
    tool_id = tc.get("id", "")
    orch = getattr(config, "tool_orchestrator", None)
    if orch is None:
        messages.append({"role": "tool", "content": "Error: request_tools unavailable (no tool orchestrator).",
                         "tool_call_id": tool_id})
        return None
    try:
        content = orch.get_tool_catalog().strip()
        if not content:
            logger.warning(
                "[AGENTIC.DEBUG] react_loop - request_tools_categories returned EMPTY "
                "(SERVER shipped no tool_category_index)"
            )
            content = "No tool categories available."
    except Exception as e:
        logger.error(f"[AGENTIC.DEBUG] react_loop - request_tools_categories failed: {e}")
        content = f"Error listing categories: {e}"
    messages.append({"role": "tool", "content": content, "tool_call_id": tool_id})
    logger.info(f"[AGENTIC.DEBUG] react_loop - request_tools_categories -> {len(content)} chars of category index")
    return None


async def _handle_request_tools_call(tc: Dict, config: Any, messages: List[Dict]) -> Optional[List[Dict]]:
    """Intercept a request_tools call: grow the schema, never dispatch to ToolExecutor.

    request_tools is the lazy-schema escape hatch owned by the loop. It resolves the
    requested names (+ their folder families) via the orchestrator, sets the grown schema
    on config, appends a synthetic tool result, and returns the new schema so the caller
    can re-count its token cost. Returns None when no orchestrator is available.
    """
    func = tc.get("function", {}) if isinstance(tc, dict) else {}
    tool_id = tc.get("id", "")

    try:
        args_raw = func.get("arguments", "{}") if isinstance(func, dict) else "{}"
        args = json.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {})
    except (ValueError, RecursionError):
        args = {}
    names = args.get("names") if isinstance(args, dict) else []
    if not isinstance(names, list) or not names or any(not isinstance(n, str) or not n.strip() for n in names):
        messages.append({"role": "tool", "tool_call_id": tool_id,
                         "content": input_error("request_tools", "names must be a non-empty array of category or tool names")})
        return None

    orch = getattr(config, "tool_orchestrator", None)
    if orch is None:
        content = "Error: request_tools unavailable (no tool orchestrator)."
        messages.append({"role": "tool", "content": content, "tool_call_id": tool_id})
        return None

    def _name_of(d: Any) -> str:
        return d.get("function", {}).get("name", "") if isinstance(d, dict) else ""

    try:
        current = list(getattr(config, "ollama_tools", None) or [])
        current_names = {_name_of(d) for d in current}
        new_schema = await orch.inject_tools(
            current, names, api_key=getattr(config, "api_key", None),
        )
        config.ollama_tools = new_schema
        added_defs = [d for d in new_schema if _name_of(d) not in current_names]
        added = sorted(_name_of(d) for d in added_defs)
        available = {_name_of(d) for d in new_schema}
        content = f"Loaded {len(added)} tool(s): {added}. They are callable now."
        other = sorted(set(names) - available)
        if other:
            content += (f" Unknown names: {other}. "
                        "Call request_tools_categories to see the exact category and tool names.")
        # The full calling contract of every tool that just entered the schema: the model
        # must never guess parameters from a one-line purpose.
        from tools.remote_tools.orchestrator import schemas_text as _schemas_text
        _schemas = _schemas_text(added_defs)
        if _schemas:
            content += "\n\nFull schemas of the loaded tools:\n" + _schemas
        # MCP notes are lazy like the schemas: surface a server's own usage instructions
        # only now that its tools were actually pulled into this turn's schema.
        _mcp_notes = _mcp_instructions_for_tools(config, added)
        if _mcp_notes:
            content += "\n\n" + _mcp_notes
        logger.info(
            f"[AGENTIC.DEBUG] react_loop - request_tools({sorted(names)}) -> schema "
            f"{len(new_schema)} tool(s), added {added or 'none'}"
        )
    except Exception as e:
        logger.error(f"[AGENTIC.DEBUG] react_loop - request_tools failed: {e}")
        content = f"Error adding tools: {e}"
        new_schema = None

    messages.append({"role": "tool", "content": content, "tool_call_id": tool_id})
    return new_schema


async def _recover_markup_tools(
    config: Any,
    messages: List[Dict],
    names: List[str],
    injected_names: set,
) -> Optional[List[Dict]]:
    """Auto-recover a tool call the model wrote as literal text.

    When a tool is not in the schema, a tool-capable model sometimes writes the call as
    plain-text markup instead of a native ``tool_calls`` delta, so nothing runs. Resolve the
    named tool the same way request_tools would (inject it + its folder family) and ask
    for a native call without replaying the malformed markup. Returns the new schema only when something was actually
    added; None otherwise (unknown/hallucinated name, no orchestrator, already attempted) so
    the caller falls back to a warning and normal flow.
    """
    orch = getattr(config, "tool_orchestrator", None)
    current = list(getattr(config, "ollama_tools", None) or [])

    def _name_of(d: Any) -> str:
        return d.get("function", {}).get("name", "") if isinstance(d, dict) else ""

    existing = {_name_of(d) for d in current}
    fresh = [n for n in names if n and n not in existing and n not in injected_names]
    if orch is None or not fresh:
        return None
    injected_names.update(fresh)

    try:
        new_schema = await orch.inject_tools(
            current, fresh, api_key=getattr(config, "api_key", None),
        )
    except Exception as e:
        logger.error(f"[AGENTIC.DEBUG] react_loop - markup auto-recovery failed: {e}")
        return None

    config.ollama_tools = new_schema
    added = sorted(_name_of(d) for d in new_schema if _name_of(d) not in existing)
    if not added:
        # The names were not in the catalog (hallucinated) - nothing grew, so do not loop.
        return None

    _notice = (
        "[SYSTEM NOTICE] You wrote a tool call as plain text because that tool was not in "
        f"your available schema. It is now available natively: {', '.join(added)}. Re-issue "
        "the call as a REAL tool call (not as text) and continue."
    )
    _mcp_notes = _mcp_instructions_for_tools(config, added)
    if _mcp_notes:
        _notice += "\n\n" + _mcp_notes
    messages.append({"role": "user", "content": _notice})
    logger.info(
        f"[AGENTIC.DEBUG] react_loop - markup auto-recovery: {sorted(fresh)} -> schema "
        f"{len(new_schema)} tool(s), added {added}"
    )
    return new_schema


