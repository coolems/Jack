"""Agentic chat mode logic - AI with tool orchestration and ReAct loop.

Thin wrapper that imports from focused modules:
- tool_executor.py: ToolExecutor class
- react_loop.py: Main ReAct loop control flow
- provider_call.py: Provider call with automatic restart
"""

import logging
from typing import List, Dict, Any
from dataclasses import dataclass, field

from .base_mode import BaseModeConfig, build_messages
from .tool_executor import ToolExecutor
from .react_loop import run_react_loop


logger = logging.getLogger("COOLEMS.Logic.Agentic")


# Lazy-import ToolCompilationError to avoid circular dependency at module load time
_TOOL_COMPILATION_ERROR: Any = None
_TOOL_COMPILATION_ERROR_RESOLVED = False


def _get_tool_compilation_error():
    """Get the ToolCompilationError class (lazy import, resolved ONCE).

    A constant: resolved once and cached (including "not available"), so a hot error path
    is an attribute read."""
    global _TOOL_COMPILATION_ERROR, _TOOL_COMPILATION_ERROR_RESOLVED
    if _TOOL_COMPILATION_ERROR_RESOLVED:
        return _TOOL_COMPILATION_ERROR
    try:
        from tools.remote_tools.dynamic_loader import ToolCompilationError
        _TOOL_COMPILATION_ERROR = ToolCompilationError
    except ImportError:
        # Fallback for when running in CLIENT context where module path differs
        try:
            from CLIENT.tools.remote_tools.dynamic_loader import ToolCompilationError
            _TOOL_COMPILATION_ERROR = ToolCompilationError
        except ImportError:
            _TOOL_COMPILATION_ERROR = None
    _TOOL_COMPILATION_ERROR_RESOLVED = True
    return _TOOL_COMPILATION_ERROR


@dataclass
class AgenticModeConfig(BaseModeConfig):
    """Configuration for agentic chat mode — inherits shared fields from BaseModeConfig"""

    # Tool execution (agentic-only)
    tool_orchestrator: Any = None
    ollama_tools: List[Dict] = field(default_factory=list)
    
    # API key for role-based permission checking
    api_key: str = None

    # The submitting connection's client IP. Published as the turn's owner_ip ContextVar
    # (download jobs queued this turn are stamped with it) - a legacy workspace row has
    # no owner of its own to copy.
    owner_ip: str | None = None


async def agentic_mode(
    config: AgenticModeConfig,
    conversation_history: List[Dict],
    enhanced_message: str,
    media_files: List[str] = None
) -> str:
    """Run agentic chat mode with tool orchestration and ReAct loop."""
    
    logger.info("="*60)

    from app.prompts import with_workspace_working_root
    from app.utils.common import resolve_working_root_for_conv
    from .react_loop import AgentTurnContext

    turn_root = resolve_working_root_for_conv(config.conversation_id)
    agent_system = with_workspace_working_root(config.system_prompt, turn_root)

    # M7: ONE per-turn context owns mutable run state (working root, attachments, turn-private
    # tool schema, loop state, usage/outcome). The loop activates its ContextVars with reset
    # tokens, so a nested sub-agent restores the parent turn instead of clearing it.
    # owner_ip = the submitting connection: from_config falls back to the workspace row's
    # owner when it is None, which is 'unknown' for legacy rows.
    turn_context = AgentTurnContext.from_config(
        config, working_root=turn_root,
        owner_ip=getattr(config, "owner_ip", None),
    )
    turn_context.bind_config(config)

    # MCP server instructions are NOT appended here. An MCP server is an external process or
    # endpoint and its text may describe its tools but must never sit in the turn's system
    # prompt as policy. Its usage notes are delivered on demand instead, exactly when its
    # tools enter the schema via request_tools (see react_loop._mcp_instructions_for_tools),
    # so a turn that never touches MCP pays no tokens for it.

    # Tool category index: a compact category -> tools index scanned from the builtin tree. Appended as
    # DATA so the model can discover every tool category without paying for its full JSON
    # schema — it pulls a category's tools on demand with request_tools. This is the ONLY
    # copy of the index: there is no request_tools_categories tool repeating it.
    # A no-op when the SERVER shipped no index (legacy server / zero tools).
    try:
        _orch = getattr(config, "tool_orchestrator", None)
        _catalog = _orch.get_tool_catalog() if _orch is not None else ""
        if _catalog:
            agent_system += "\n\n" + _catalog
            logger.info(f"[AGENTIC.DEBUG] +tool catalog ({len(_catalog)} chars)")
        else:
            # Fail loud: without the catalog the model has NO discovery data and can only
            # guess. The orchestrator already logged the cause + attempted its fallback.
            logger.warning(
                "[AGENTIC.DEBUG] tool catalog EMPTY - the agent will have no category "
                "discovery data this turn (check the SERVER tools_response)"
            )
    except Exception as e:
        logger.debug(f"[AGENTIC.DEBUG] tool catalog unavailable (non-fatal): {e}")

    # Add image context if images are present (2026-08-23 fix: VISION-FIRST policy).
    # The uploaded pixels ride on THIS message as base64 (see build_messages below),
    # so the model can SEE them directly. transcribe_image is ONLY for explicit OCR asks -
    # it must never be the default reaction to an attached image.
    if config.image_data and config.image_paths:
        image_context = """
IMPORTANT - Images attached to this message (VISION-FIRST):
The actual pixels of exactly these images are included as base64 with this very message, so you can SEE them directly:
""" + "\n".join([f"- {path}" for path in config.image_paths]) + """

RULES:
1. Answer from what you see. Do NOT call any tool just to look at an attached image - the pixels are already here with this message.
2. Only the files listed above exist for this message; never invent other image filenames.
3. Use transcribe_image (OCR) ONLY when the user explicitly asks to transcribe / extract text from these images ("transcribe", "extract the text", "what does it say"). Never run OCR by default just because an image is attached - seeing the image is not the same as transcription.
4. For any image that is NOT attached (a file on disk, a screenshot, a saved copy), use view_image to SEE it. transcribe_image is never the way to look at an image - only the explicit OCR ask from rule 3. To describe what an image shows, view_image is ALWAYS the tool."""
        agent_system += image_context


    # Per-turn attached images are already owned by turn_context (from config.image_data /
    # image_paths); run_react_loop activates them as a task-local ContextVar for this run.

    # Prepare messages for agent loop using shared helper
    messages = build_messages(
        system_prompt=agent_system,
        conversation_history=conversation_history,
        user_message_content=enhanced_message,
        image_data=config.image_data,
    )

    # Initialize tool executor with provider and API key
    logger.debug("[AGENTIC.DEBUG] agentic_mode() - Initializing ToolExecutor")
    
    # DEBUG: Trace what we are passing to ToolExecutor
    logger.debug(f"[AGENTIC.DEBUG] config.tool_orchestrator = {config.tool_orchestrator} (type={type(config.tool_orchestrator).__name__})")
    if config.tool_orchestrator is None:
        logger.error("[AGENTIC.DEBUG] CRITICAL BUG: tool_orchestrator is None! Will cause execute_tool error.")
    
    tool_executor = ToolExecutor(
            config.tool_orchestrator,
            provider=config.provider,
            current_model=config.model,
            api_key=config.api_key,
            # M7: the context supplies cycle/session_timer/channel defaults and the
            # turn's I/O identity for nested calls.
            turn_context=turn_context,
        )

    logger.info("Working root for turn (conv=%s): %s", config.conversation_id, turn_root)

    # Run the ReAct loop (it activates turn_context for the whole run)
    try:
        return await run_react_loop(
            config, messages, tool_executor, conversation_history,
            context=turn_context,
        )
    except Exception as e:
        # CRITICAL FIX: Check for ToolCompilationError BEFORE catching generic RuntimeError.
        # ToolCompilationError inherits from RuntimeError and was being caught by the 
        # (ConnectionError, TimeoutError, RuntimeError, FileNotFoundError) tuple below,
        # which caused it to be logged as "PROVIDER ERROR" - completely hiding the real
        # compilation failure from the user and triggering useless retries.
        tool_comp_error = _get_tool_compilation_error()
        if tool_comp_error and isinstance(e, tool_comp_error):
            logger.error(f"[AGENTIC.DEBUG] agentic_mode() - TOOL COMPILATION FAILED (non-retryable): {e}")
            raise  # Re-raise immediately — do NOT retry compilation errors
        
        # Original provider error handling for connection/network issues only
        if isinstance(e, (ConnectionError, TimeoutError, FileNotFoundError)):
            logger.error("[AGENTIC.DEBUG] agentic_mode() - PROVIDER ERROR")
            raise
        # All other unexpected errors
        logger.error(f"[AGENTIC.DEBUG] agentic_mode() - UNEXPECTED ERROR: {type(e).__name__}: {e}")
        raise
    finally:
        # No global state to clear: run_react_loop resets the context's ContextVar tokens
        # on exit (nested-safe). Kept as the exception-logging wrapper above.
        pass
