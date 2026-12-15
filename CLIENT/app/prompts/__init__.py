"""System prompt on the CLIENT - composed locally from the local DNA + prompt contract.

The prompt text (identity + tool contract + plan-log rules) is CLIENT-owned code:
``generic_tool_prompt.py`` / ``planning_prompt.py`` / ``builder.py`` sit next to this
file and the identity comes from ``app.dna``. ``get_system_prompt()`` builds the tool-turn
prompt, ``get_chat_prompt()`` the plain-chat prompt (identity only); both are built once
and cached. The CLIENT supplies workspace context per tool turn.

with_response_language_tag(prompt) appends the response-language rule: the model opens
every final answer with [LANG:xx] (the ISO 639-1 code of the language it wrote the
answer in). The transport strips that header and forwards the language as a `lang`
frame - the signal that the final answer started streaming and which voice speaks it.
"""

import logging
import re

from .builder import build_chat_prompt, build_system_prompt, get_agent_system_prompt
from .generic_tool_prompt import GENERIC_TOOL_PROMPT
from .get_time_awareness_instruction import get_time_awareness_instruction
from .planning_prompt import PLANNING_PROMPT

logger = logging.getLogger("COOLEMS.Prompts")

_SYSTEM_PROMPT: str = ""
_CHAT_PROMPT: str = ""

#: Appended to every turn prompt (chat + agentic). The model writes the tag as the
#: header of its final answer; the transport strips it before anything downstream sees
#: the text and emits it as the `lang` frame (answer-started + TTS language).
RESPONSE_LANG_RULE = (
    "## RESPONSE LANGUAGE TAG\n"
    "Start every final answer with [LANG:xx] on its own line, where xx is the "
    "ISO 639-1 code (two lowercase letters) of the language you actually wrote the "
    "answer in. It is a control header stripped by the client - not part of the "
    "answer. Use the same language as the user's message unless they ask otherwise."
)

#: Appended to every turn prompt (chat + agentic): the UI renders markdown images in
#: the answer, so a workspace-relative target is how the AI SHOWS a picture to the
#: user - no tool call, no side channel (2026-12-14 user request).
SHOW_IMAGES_RULE = (
    "## SHOWING IMAGES TO THE USER\n"
    "The chat renders markdown images inside your answer. To SHOW the user a "
    "picture, write a markdown image whose target is a file inside the workspace: "
    "![short caption](.temp/images/car.jpg). For a picture from the internet, "
    "first download it into the workspace (python_exec with urllib/requests, or "
    "the download_file tool), then write the markdown image with its "
    "workspace-relative path. The UI loads it through the authenticated download "
    "endpoint, so the picture appears in the answer and survives a reload. "
    "Absolute disk paths and non-image files are refused."
)


def _dna_identity_text() -> str:
    """Local DNA identity text (no working_root line - added per turn)."""
    from app.dna import get_agent
    return get_agent().get_identity(include_working_root=False)


def get_system_prompt() -> str:
    """Prompt for tool turns (identity + tool contract + plan-log rules), built once."""
    global _SYSTEM_PROMPT
    if not _SYSTEM_PROMPT:
        _SYSTEM_PROMPT = build_system_prompt(_dna_identity_text())
    return _SYSTEM_PROMPT


def get_chat_prompt() -> str:
    """Prompt for plain chat turns (identity only), built once."""
    global _CHAT_PROMPT
    if not _CHAT_PROMPT:
        _CHAT_PROMPT = build_chat_prompt(_dna_identity_text())
    return _CHAT_PROMPT


def with_workspace_working_root(prompt: str, working_root: str) -> str:
    """Add the same turn-local root that the tools will use."""
    prompt = re.sub(r"^Your working_root \(default file operations folder\) is:[^\n]*\n?", "", prompt, flags=re.MULTILINE)
    prompt = re.sub(
        r"^## IMPORTANT - YOUR ROOT FOLDER\r?\n- Your root folder is dynamically set in your identity[^\n]*"
        r"(?:\r?\n- [^\n]*)*",
        "", prompt, flags=re.MULTILINE,
    )
    return (
        f"{prompt.rstrip()}\n\n## WORKSPACE FOR THIS TURN\n"
        f"Your working_root (default file operations folder) is: {working_root}\n"
        "Tools already start in this folder; use an empty directory argument for the root. "
        "Use relative subdirectories without prefixing them with the workspace folder name.\n"
    ).lstrip()


def with_response_language_tag(prompt: str) -> str:
    """Append the response-language rule (idempotent).

    Applied to every turn prompt so each final answer opens with its [LANG:xx]
    header; the transport strips it and reports the language to the UI as a frame."""
    if not prompt:
        prompt = ""
    if "## RESPONSE LANGUAGE TAG" in prompt:
        return prompt
    sep = "\n\n" if prompt.strip() else ""
    return f"{prompt.rstrip()}{sep}{RESPONSE_LANG_RULE}\n"


def with_show_images_rule(prompt: str) -> str:
    """Append the show-images rule (idempotent).

    Applied to every turn prompt so the model knows the chat renders markdown images
    and a workspace-relative target is how it SHOWS a picture to the user."""
    if not prompt:
        prompt = ""
    if "## SHOWING IMAGES TO THE USER" in prompt:
        return prompt
    sep = "\n\n" if prompt.strip() else ""
    return f"{prompt.rstrip()}{sep}{SHOW_IMAGES_RULE}\n"


__all__ = [
    "build_system_prompt", "build_chat_prompt", "get_agent_system_prompt",
    "get_time_awareness_instruction", "GENERIC_TOOL_PROMPT", "PLANNING_PROMPT",
    "get_system_prompt", "get_chat_prompt",
    "with_workspace_working_root", "with_response_language_tag", "RESPONSE_LANG_RULE",
    "with_show_images_rule", "SHOW_IMAGES_RULE",
]
