"""RemoteToolOrchestrator - tool catalog, schema growth and dispatch for the CLIENT.

All tool code lives on the CLIENT (``CLIENT/tools/builtin``). The SERVER ships policy only
in ``tools_response``: the explicit ``allowed_tools`` list, ``python_exec_blocked_libs`` and
the profile ``role``. The catalog (definitions, categories, prompt indexes) is scanned from
local disk and filtered to exactly the allowed names; a tool is compiled from its local
source file on first use (AST-guarded). Shared modules become a 'tools' namespace package
in sys.modules so sibling imports resolve.
"""

import asyncio
import inspect
import logging
from typing import Any, Callable, Dict, List, Optional

from app.background_job_schema import (
    START, COLLECT, STATUS, CANCEL, BACKGROUND_TOOLS,
)

from .tool_cache import ToolCache
from .tool_fetcher import ToolFetcher
from .dynamic_loader import DynamicModuleLoader, ToolCompilationError

logger = logging.getLogger("COOLEMS.Tools.Remote.Orchestrator")


def _def_name(d: Any) -> str:
    """Tool name from a definition dict ('' when malformed)."""
    if not isinstance(d, dict):
        return ""
    return d.get("definition", d).get("function", {}).get("name", "")


#: The escalation escape hatch. Always present in the per-turn schema so the model can
#: pull any catalogued tool into the schema on demand (see inject_tools + the react_loop
#: request_tools intercept). A control-flow tool owned by the loop — never dispatched to
#: ToolExecutor. The category index is already in the system prompt, so a category name
#: from it is the only discovery lookup the model needs.
REQUEST_TOOLS_DEFINITION = {
    "type": "function",
    "function": {
        "name": "request_tools",
        "description": (
            "Load tools into this turn's available schema. Pass CATEGORY names from the "
            "category index in your prompt to load a whole category, or exact tool names "
            "to load single tools. Each requested tool becomes callable immediately - its "
            "native schema is sent with the next request."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Category names or exact tool names to make available.",
                },
            },
            "required": ["names"],
        },
    },
}

#: CLIENT-local tools are never in the SERVER catalog (the SERVER does not know them).
#: Appended to the catalog so the model can still discover + request them. Dynamic
#: mcp__<server>__<tool> names are discovered via list_mcp_servers and loaded on demand
#: with request_tools (which also surfaces that server's own usage notes) - never sent
#: to the prompt up front.
_LOCAL_TOOL_HINTS = (
    "\n\n## CLIENT-local (also available on request)\n"
    "- ask_user_question — ask the user a question on a card (blocking or timed)\n"
    "- list_mcp_servers / list_mcp_resources / list_mcp_resource_templates / "
    "read_mcp_resource — list_mcp_servers returns exact requestable names. Use those schemas, "
    "not raw network calls. Prefer native job IDs and collect outputs instead of resubmitting.\n"
    "- For independent workspace reads or long python_exec/run_tests runs, load the tool "
    "with request_tools, then use start_background_job, check_background_jobs, "
    "collect_background_job and cancel_background_job to overlap work.\n"
    "- Flow: the category index above lists every category; a category name in request_tools "
    "loads that whole category; an exact tool name loads that single tool. Either way the "
    "loaded tools' native schemas are sent with your next request - call them exactly as "
    "documented, never guess a parameter."
)


class RemoteToolOrchestrator:
    """Tool catalog, schema growth and dispatch for the CLIENT's builtin tools.

    Policy (allowed_tools) comes from the SERVER on first use; every tool's definition
    and code is read from ``CLIENT/tools/builtin`` on this machine."""

    def __init__(self, provider=None, ollama_url: str = None):
        self.provider = provider
        self.ollama_url = ollama_url

        # Core components
        self._cache = ToolCache()
        self._fetcher = ToolFetcher(provider) if provider else None
        self._loader = DynamicModuleLoader()  # working root is published per turn via the tools.utils ContextVar (2026-10-09)

        # Runtime tool registry (name -> callable)
        self.tools: Dict[str, Callable] = {}

        # Config constants injected into every tool's exec globals
        self._config_constants: Dict[str, Any] = {}

        # Initialization tracking (2026-08-29 threadless refactor): no
        # threading.Lock and no executor. Everything runs on the single event
        # loop, so overlapping callers are deduplicated by sharing one in-flight
        # asyncio task instead of locking a worker thread.
        self._initialized = False
        self._init_task: Optional[asyncio.Task] = None

        logger.info("RemoteToolOrchestrator initialized (zero tools — policy fetched from SERVER on first use)")

    # NOTE: no set_working_root() here on purpose - each workspace's folder lives in its own
    # conversations.working_root DB row; agentic_mode() resolves the active turn's value and
    # publishes it via set_current_working_root(), so nothing has to be propagated (2026-10-09).

    # --- Lazy initialization (called automatically when first needed) ---

    async def _ensure_initialized(self) -> bool:
        """Fetch the SERVER tool policy if not already done - single loop, no threads.

        One shared in-flight task dedupes overlapping callers; nothing needs a lock because
        only the event-loop thread touches this state."""
        # Fast path - already initialized with data
        if self._initialized:
            return True

        # Another coroutine is already fetching — share its result (dedupe).
        if self._init_task is not None and not self._init_task.done():
            try:
                await self._init_task
            except asyncio.CancelledError:
                logger.error("[INIT] Lazy init task cancelled (timeout) — will retry on next call")
                return False
            except Exception as e:
                logger.error(f"[INIT] Lazy init failed while sharing in-flight task: {e}")
                return False
            return self._initialized

        # Start the fetch on THIS loop. create_task accepts a task 'name' since
        # Python 3.8; fall back to ensure_future (no name) for older venvs.
        try:
            self._init_task = asyncio.create_task(
                self.initialize_from_server(), name="remote-tools-init"
            )
        except TypeError:  # pre-3.8 loop without the name kwarg
            self._init_task = asyncio.ensure_future(self.initialize_from_server())
        try:
            count = await asyncio.wait_for(asyncio.shield(self._init_task), timeout=30)
        except asyncio.TimeoutError:
            logger.error("[INIT] Lazy init TIMEOUT — SERVER did not respond within 30s")
            self._init_task.cancel()
            return False
        except Exception as e:
            logger.error(f"[INIT] Lazy init ERROR — {e}", exc_info=True)
            return False
        finally:
            # The task object is done; drop the reference so a later call
            # (after a failure, or after clear_tools()) starts a fresh fetch.
            self._init_task = None

        if count > 0 or self._initialized:
            self._initialized = True
            logger.info(f"[INIT] Lazy init SUCCESS — {count} allowed tool(s), local catalog built")
            return True
        else:
            logger.error("[INIT] Lazy init FAILED — no tools available for this profile")
            return False

    async def initialize_from_server(self) -> int:
        """Fetch the SERVER tool policy (allowed_tools, role, blocked-libs).

        Returns the number of tools. Awaiting on the running loop; install_from_response()
        builds the local catalog from the policy payload."""
        if not self._fetcher or not self.provider:
            logger.error("Cannot initialize — no provider connected")
            return 0

        try:
            result = await self._fetcher.fetch_tools()
        except Exception as e:
            logger.error(f"Failed to fetch tool policy from SERVER: {e}", exc_info=True)
            return 0

        if result is None:
            logger.error("fetch_tools returned None — SERVER may be unavailable")
            return 0

        try:
            return self.install_from_response(result)
        except Exception as e:
            logger.error(f"Failed to process tools_response policy: {e}", exc_info=True)
            return 0

    def install_from_response(self, result: Dict[str, Any]) -> int:
        """Install the SERVER policy payload and build the local tool catalog (NO network I/O).

        *result* carries policy only: ``allowed_tools`` (explicit list of tool names this
        profile may use), ``python_exec_blocked_libs`` and ``role``. Every allowed tool is
        looked up in ``CLIENT/tools/builtin``; tools not listed are never offered.
        Returns the number of allowed tools."""
        try:
            from . import local_sources
            from .scanner import (
                build_category_index, build_tool_catalog, builtin_tools_dir, scan_tool_definitions,
            )

            allowed = result.get("allowed_tools")
            if not isinstance(allowed, list):
                logger.error("tools_response carried no explicit allowed_tools list - no tools available")
                allowed = []
            allowed_set = {n for n in allowed if isinstance(n, str)}

            all_defs, _names, all_categories = scan_tool_definitions(builtin_tools_dir())
            definitions = sorted(
                (d for d in all_defs if _def_name(d) in allowed_set),
                key=_def_name,
            )
            categories = {n: c for n, c in all_categories.items() if n in allowed_set}
            tool_catalog = build_tool_catalog(definitions, categories)
            category_index = build_category_index(definitions, categories)

            missing = sorted(allowed_set - {_def_name(d) for d in definitions})
            if missing:
                logger.warning(f"[INIT] allowed_tools names with no local tool file: {missing}")

            # Config constants: local client values + the profile's role / blocked-libs policy.
            self._config_constants = local_sources.get_config_constants()
            self._config_constants["CURRENT_USER_ROLE"] = result.get("role", "user")
            blocked = result.get("python_exec_blocked_libs")
            if blocked is not None:
                self._config_constants["PYTHON_EXEC_BLOCKED_LIBS"] = blocked
                logger.info(f"[INIT] python_exec blocked-libs set from SERVER: {len(blocked)} module(s)"
                            + (" (EMPTY = allow everything)" if len(blocked) == 0 else ""))

            self._cache.set_definitions(definitions, sorted(allowed_set))
            self._cache.set_categories(categories)
            self._cache.set_catalog(tool_catalog)
            self._cache.set_category_index(category_index)

            # Shared modules are read from the local builtin tree and installed into sys.modules.
            self._loader.set_config_constants(self._config_constants)
            shared_sources = local_sources.get_shared_sources()
            if shared_sources:
                if not self._loader.install_shared_modules(shared_sources):
                    logger.warning("Failed to install some shared modules from local disk")

            self._initialized = True
            logger.info(f"Remote tools initialized: {len(definitions)} tool(s) allowed "
                        f"(local catalog {len(all_defs)}, allowed list {len(allowed_set)})")
            return len(definitions)

        except Exception as e:
            logger.error(f"Failed to install tools_response policy: {e}", exc_info=True)
            return 0

    # --- Public interface (matches ToolOrchestrator) ---

    async def local_definitions(self, api_key: str = None) -> List[Dict]:
        """CLIENT-LOCAL definitions only (ask_user_question + MCP tools), role-filtered.

        No network I/O: the builtin definitions are already cached, so the ReAct loop can
        re-merge these mid-turn when an MCP server connects after the turn started. Builtin
        names are excluded - a builtin tool would shadow the local handler."""
        try:
            from tools.local_ask_registry import definitions as _local_definitions
            from tools.local_registry import definitions as _mcp_definitions
            from app.keys import get_key_role
            role = get_key_role() if api_key else None
            return list(_local_definitions(role)) + list(_mcp_definitions(role))
        except Exception as e:
            logger.debug(f"[LOCAL-TOOLS] definitions unavailable ({e}) - remote schema only")
            return []

    def local_tool_names(self) -> set:
        """Every name owned by a CLIENT-LOCAL seam, regardless of role or connectivity.

        The ReAct loop needs this to tell a local tool apart from a builtin one when it
        re-merges the schema mid-turn: a local name that is no longer offered must be
        REMOVED, not kept as if it were a builtin."""
        names: set = set()
        try:
            from tools.local_ask_registry import local_tool_names as _ask_names
            names.update(_ask_names())
        except Exception:
            pass
        try:
            from tools.local_registry import local_tool_names as _mcp_names
            names.update(_mcp_names())
        except Exception:
            pass
        return names

    async def get_ollama_tools(self, api_key: str = None) -> List[Dict]:
        """Return ONLY the definition dicts for the LLM - no extra fields.

            [{"type": "function", "function": {"name": "...", ...}}]

        Triggers lazy initialization on first call. CLIENT-LOCAL tools (ask_user_question) are
        merged in HERE - their handler owns a card and a Future on this machine - and are role
        filtered on the CLIENT because the SERVER never sees those names."""
        # Lazy init — fetch the policy from the SERVER on first use
        await self._ensure_initialized()

        defs = self._cache.get_definitions()

        if not defs:
            logger.warning("get_ollama_tools called but no definitions cached — policy may be unavailable")

        # Extract ONLY the definition field of each cached entry
        allowed = self._cache.get_allowed_tools()
        tool_defs = [d.get("definition", d) for d in defs if allowed is None or _def_name(d) in allowed]

        local = await self.local_definitions(api_key)
        if local:
            # A builtin tool with the same name would shadow the local handler,
            # so local names win: the registry is the dispatcher, the schema is the promise.
            remote_names = {t.get("function", {}).get("name") for t in tool_defs}
            local = [d for d in local if d.get("function", {}).get("name") not in remote_names]
            tool_defs.extend(local)
            logger.info(f"get_ollama_tools: +{len(local)} CLIENT-local tool(s) "
                        f"({sorted(d.get('function', {}).get('name', '') for d in local)})")

        logger.info(f"get_ollama_tools: returning {len(tool_defs)} tool definitions")
        return tool_defs

    def get_tool_catalog(self) -> str:
        """Category discovery index for the agent prompt (builtin index + local hints).

        Sync: the index was cached by install_from_response during lazy init, which the
        handler's base_tools() call has already awaited before the turn runs. Returns the
        local hints alone when the profile allows no builtin tools."""
        index = self._cache.get_category_index()
        if not index.strip():
            logger.warning(
                "[TOOLS] no builtin tools allowed for this profile - model will only see "
                "CLIENT-local hints"
            )
        return index + _LOCAL_TOOL_HINTS

    async def base_tools(self, api_key: str = None) -> List[Dict]:
        """The per-turn schema: ONLY the request_tools control-flow tool.

        No tool schemas are sent up front. The category index is already in the system
        prompt, so the model calls request_tools with a category name (or exact tool name)
        to pull those tools into the schema."""
        await self._ensure_initialized()
        return [REQUEST_TOOLS_DEFINITION]

    async def inject_tools(self, current_schema: List[Dict], names: List[str],
                           api_key: str = None) -> List[Dict]:
        """Grow the schema to include the requested categories / tools + their folder families.

        Resolves each requested name against the cached remote definitions: a CATEGORY name
        loads that whole folder (every tool of the category, with its description), an exact
        tool name loads that tool plus its folder family. CLIENT-local seams are resolved by
        exact name. Returns the new complete schema (remote + local + the request_tools
        control-flow tool). Idempotent: tools already present and the control-flow tool are
        kept, never duplicated.
        """
        await self._ensure_initialized()

        categories = self._cache.get_categories()
        allowed = self._cache.get_allowed_tools()
        defs = self._cache.get_definitions()

        requested = {n for n in (names or []) if isinstance(n, str) and n.strip()}
        folders_to_add = set()
        for d in defs:
            name = _def_name(d)
            if name in requested and categories.get(name):
                folders_to_add.add(categories[name])
        # A requested name may be a CATEGORY name from the catalog (e.g. "exec_tools"),
        # not a tool name. Resolve it to the whole folder so the model's intent is honoured
        # instead of resolving to nothing and stalling the markup auto-recovery.
        folders_to_add |= requested & {c for c in categories.values() if c}

        local = await self.local_definitions(api_key)
        local_by_name = {_def_name(d): d for d in local}

        existing = {_def_name(d) for d in (current_schema or [])}

        out: List[Dict] = []
        seen: set = set()

        def _add(d: Dict) -> None:
            name = _def_name(d)
            if name and name not in seen:
                seen.add(name)
                out.append(d)

        # Remote: keep already-granted + add the requested folders' tools (role-filtered).
        for d in defs:
            name = _def_name(d)
            if allowed is not None and name not in allowed:
                continue
            if name in existing or name in requested or categories.get(name) in folders_to_add:
                _add(d["definition"] if "definition" in d else d)

        # Local: keep already-granted + add explicitly requested local tools.
        for name, d in local_by_name.items():
            if name in existing or name in requested:
                _add(d)

        # request_tools always stays; background-job control tools appear once the
        # schema actually holds a tool that is allowed to run detached.
        if seen.intersection(BACKGROUND_TOOLS):
            _add(START)
            _add(COLLECT)
            _add(STATUS)
            _add(CANCEL)
        _add(REQUEST_TOOLS_DEFINITION)

        added = sorted(seen - existing)
        logger.info(
            f"inject_tools: requested={sorted(requested)} -> schema {len(out)} tool(s) "
            f"(added: {added or 'none'})"
        )
        return out

    async def is_tool_allowed(self, tool_name: str, api_key: str = None) -> bool:
        """Check if a tool name exists in our registry.

        CLIENT-local tools count as allowed only when the role gate passes."""
        await self._ensure_initialized()  # Ensure tools are loaded first

        try:
            from tools.local_ask_registry import is_local_tool, allowed_for_role
            from app.keys import get_key_role
            if is_local_tool(tool_name):
                role = get_key_role() if api_key else None
                return allowed_for_role(tool_name, role)
        except Exception:
            pass

        # MCP names (the 4 meta-tools + dynamic mcp__<server>__<tool>) are gated here too.
        try:
            from tools.local_registry import is_local_tool as _mcp_is_local, allowed_for_role as _mcp_allowed
            from app.keys import get_key_role
            if _mcp_is_local(tool_name):
                return _mcp_allowed(tool_name, get_key_role() if api_key else None)
        except Exception:
            pass

        allowed = self._cache.get_allowed_tools()
        if allowed is not None and tool_name not in allowed:
            return False
        return any(
            _def_name(d) == tool_name
            for d in self._cache.get_definitions()
        )

    async def get_tool_names(self, api_key: str = None) -> list:
        """Get all known tool names (remote + CLIENT-local)."""
        await self._ensure_initialized()  # Ensure tools are loaded first
        allowed = self._cache.get_allowed_tools()
        names = sorted(_def_name(d) for d in self._cache.get_definitions()
                       if allowed is None or _def_name(d) in allowed)
        try:
            from tools.local_ask_registry import local_tool_names, allowed_for_role
            from app.keys import get_key_role
            role = get_key_role() if api_key else None
            names.extend(sorted(n for n in local_tool_names() if allowed_for_role(n, role)))
        except Exception:
            pass
        try:
            # MCP inventory: the 4 meta-tools plus the tools of every CONNECTED server,
            # each gated by that server's own role list (mcp_servers.json).
            from tools.local_registry import local_tool_names as _mcp_names, allowed_for_role as _mcp_allowed
            from app.keys import get_key_role
            role = get_key_role() if api_key else None
            names.extend(sorted(n for n in _mcp_names() if _mcp_allowed(n, role)))
        except Exception:
            pass
        return names

    async def get_tool_count(self, api_key: str = None) -> int:
        """Get the number of known tools."""
        await self._ensure_initialized()  # Ensure tools are loaded first
        return len(self._cache.get_definitions())

    # --- Tool loading & execution ---

    async def ensure_tool_loaded(self, tool_name: str) -> bool:
        """Compile a CLIENT-owned builtin tool from local disk (no network I/O).

        Reads the tool source, its same-folder dependency sources and its manifest from
        ``CLIENT/tools/builtin`` and compiles it through the AST-guarded loader. A compile
        failure raises ToolCompilationError (non-retryable)."""
        if self._cache.has_compiled(tool_name):
            self.tools[tool_name] = self._cache.get_compiled(tool_name)
            return True

        from . import local_sources

        bundle = local_sources.get_tool_bundle(tool_name)
        source = bundle.get("source_code")
        if not source:
            logger.error(f"Tool '{tool_name}' source not found in the builtin tools tree")
            return False

        func = self._loader.compile_tool(
            tool_name,
            source,
            shared_deps=bundle.get("shared_deps"),
            config_constants=self._config_constants if self._config_constants else None,
            tool_manifest=bundle.get("manifest"),
        )
        self._cache.set_compiled(tool_name, func)
        self.tools[tool_name] = func
        logger.info(f"Tool {tool_name} loaded and compiled from local disk")
        return True

    # ------------------------------------------------------------------
    # OUT-OF-SANDBOX NETWORK CONSENT context bridge (2026-11-24)
    # ------------------------------------------------------------------

    @staticmethod
    def _call_pyexec_with_context(func, arguments, websocket=None, conversation_id: str = None,
                                  loop=None, cycle=None, abort_event=None):
        """Run a python_exec tool call with the chat's relay context registered.

        tools.exec_tools.python_exec reads it (threading.local on a sys.modules anchor) to relay
        out-of-sandbox socket attempts to the UI approval card. Set/restored on THIS thread
        sync calls run via asyncio.to_thread, so chats never cross wires; *loop* must be captured
        on the event-loop thread first. Missing args -> no context. *cycle* is this turn's
        CycleRecorder, so relay cards become its rows. *abort_event* is the threading.Event the
        UI's Abort button sets (app.chat_bus.pyexec_abort) - python_exec polls it and kills the
        child process when it fires.
        """
        import sys as _sys, types as _types, threading as _threading

        key = "_coolems_pyexec_context"
        mod = _sys.modules.get(key)
        if mod is None:
            mod = _types.ModuleType(key)
            mod.context_local = _threading.local()
            _sys.modules[key] = mod
        local = getattr(mod, "context_local", None)
        if websocket is not None and conversation_id and loop is not None:
            local.context = {"websocket": websocket,
                             "conversation_id": conversation_id,
                             "loop": loop,
                             "cycle": cycle,
                             "abort_event": abort_event}
        elif abort_event is not None:
            # No live websocket (reattached chat / view reload): the network-consent
            # relay cannot run, but the UI Abort button must still reach the call.
            # python_exec reads abort_event from this context and the relay helper
            # returns None without a websocket (no cards; abort still works).
            local.context = {"abort_event": abort_event}
        else:
            local.context = None
        try:
            return func(**arguments)
        finally:
            local.context = None

    @staticmethod
    def _call_desktop_with_context(func, arguments, conversation_id: str = None):
        """Run a Computer Use (cua_*) tool call with the chat's desktop consent channel.

        tools/computer_use/_consent.py reads it (threading.local on 'tools._consent') to decide
        which conversation may use which app. Set on the worker thread, cleared in finally, so
        concurrent chats never share grants; no conversation id -> fail closed."""
        import sys as _sys

        consent = _sys.modules.get("tools._consent")
        if consent is None or not conversation_id:
            return func(**arguments)
        try:
            consent.register_context(conversation_id)
            return func(**arguments)
        finally:
            try:
                consent.clear_context()
            except Exception:
                pass

    async def execute_tool(
    self,
    tool_name: str,
    arguments: Dict[str, Any],
    conversation_history: list = None,
    api_key: str = None,
    websocket=None,
    conversation_id: str = None,
    cycle=None,
    abort_event=None
    ) -> Any:
        """Execute a tool by name with the given arguments. Fetches if needed.

        Signature matches ToolOrchestrator; extra kwargs (conversation_history, api_key) are
        accepted and unused. ToolCompilationError is NOT caught - it ends the loop as a
        non-retryable error.

        Context kwargs: websocket / conversation_id (python_exec stores them on a threading.local
        anchor so the sandboxed child can relay consent to this chat; desktop tools carry the id
        on 'tools._consent' to verify the per-app grant) and cycle (the turn's CycleRecorder)."""
        if not await self.is_tool_allowed(tool_name, api_key):
            return f"Error: tool '{tool_name}' is not available for this role."

        # Ensure tool is loaded (may raise ToolCompilationError)
        await self.ensure_tool_loaded(tool_name)

        func = self.tools.get(tool_name)
        if not func:
            logger.error(f"Tool '{tool_name}' not found in registry after ensure_tool_loaded")
            return f"Error: Tool '{tool_name}' is not available."

        if not isinstance(arguments, dict):
            return f"Error: '{tool_name}' did not run: arguments must be a JSON object."

        try:
            # SECURITY (2026-07-15): the model must NEVER be able to set or
            # override 'working_root'/'work_folder'. The real root comes from the
            # CLIENT's own config (injected into shared utils at install time).
            # Strip any model-supplied values before calling the tool.
            arguments = dict(arguments)
            for _p in ('working_root', 'work_folder'):
                if _p in arguments:
                    logger.warning(
                        f"[SECURITY] Stripped model-supplied '{_p}' from tool "
                        f"'{tool_name}' arguments -- system working_root always wins."
                    )
                    del arguments[_p]

            # Bind before invoking the tool: a TypeError from inside the tool is
            # a runtime failure, not a bad call. The exported schema is checked upstream.
            try:
                signature = inspect.signature(func)
            except (ValueError, TypeError):
                signature = None
            if signature is not None:
                try:
                    signature.bind(**arguments)
                except TypeError as exc:
                    logger.info("Rejected arguments that do not bind to %s", tool_name)
                    return (f"Error: '{tool_name}' did not run: {exc}. "
                            "Re-issue a native tool call using its schema.")

            # Call the tool function with arguments.
            #
            # FIX (2026-08-29): sync tools MUST run OFF the event loop. The old code
            # called func() directly on uvicorn's asyncio thread, so any blocking work
            # inside a tool (python_exec's subprocess.run up to 300s, image generation,
            # heavy disk I/O) froze the ENTIRE HTTP server for the whole duration -
            # the UI's /api/tree fetch then failed and the Files tab showed
            # "Error loading files" until the tool finished. asyncio.to_thread() moves
            # blocking calls to a worker thread; coroutines are still awaited in place.
            if inspect.iscoroutinefunction(func):
                result = await func(**arguments)
            elif tool_name == "python_exec":
                # OUT-OF-SANDBOX NETWORK CONSENT (2026-11-24): register this
                # chat's relay context for the duration of the call so the
                # sandbox can ask the user about external connections.
                # Capture the running loop HERE (on the event-loop thread): the
                # helper itself runs in a worker thread and cannot see it.
                _net_loop = asyncio.get_running_loop()
                result = await asyncio.to_thread(
                    self._call_pyexec_with_context, func, arguments,
                    websocket, conversation_id, _net_loop, cycle, abort_event)
            elif tool_name.startswith("cua_"):
                # COMPUTER USE (2026-11-07): the per-app grant lives on the
                # tools._consent channel, keyed by conversation id. Set it for the
                # duration of the call so the tool can verify the grant itself.
                result = await asyncio.to_thread(
                    self._call_desktop_with_context, func, arguments, conversation_id)
            else:
                result = await asyncio.to_thread(func, **arguments)

            # Handle async functions (defensive - covers manually returned coroutine objects)
            if asyncio.iscoroutine(result):
                result = await result

            logger.debug(f"Tool {tool_name} executed successfully")
            return result

        except Exception as e:
            logger.error(f"Tool execution failed for {tool_name}: {e}")
            return f"Tool execution error: {e}"

    # --- Utility methods ---

    def get_tools_summary(self) -> Dict[str, Any]:
        """Get a summary of the current state."""
        return {
            "initialized": self._initialized,
            "cached_definitions": len(self._cache.get_definitions()),
            "compiled_tools": len(self.tools),
            "allowed_tools": self._cache.get_allowed_tools(),
            "config_constants_count": len(self._config_constants),
        }

    def get_system_prompt(self) -> str:
        """Tool-turn system prompt (built locally from the DNA + prompt contract)."""
        from app.prompts import get_system_prompt
        return get_system_prompt()

    def get_chat_prompt(self) -> str:
        """Plain-chat prompt (built locally; identity only)."""
        from app.prompts import get_chat_prompt
        return get_chat_prompt()

    def clear_tools(self):
        """Clear all cached tools (manual reset / tests only — no longer auto-called).

        The warm tool cache is kept across prompts for speed; call this explicitly to force a
        fresh policy fetch (e.g. after a role change or a SERVER redeploy).

        The working root needs no clearing - it is never stored here; each turn's value comes
        from the conversation's DB row via agentic_mode()."""
        self._initialized = False
        # (2026-08-29 threadless refactor): cancel an in-flight lazy-init task, if any —
        # after a full reset the next metadata call must start a fresh fetch.
        if self._init_task is not None and not self._init_task.done():
            self._init_task.cancel()
            self._init_task = None
        self._cache.clear_all()
        self.tools.clear()
        self._config_constants.clear()

        logger.info("RemoteToolOrchestrator: all tools cleared")
