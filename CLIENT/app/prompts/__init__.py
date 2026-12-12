"""System prompt on the CLIENT - delivered text, memory only.

The SERVER composes the prompt strings (identity + tool contract + plan-log rules)
and ships them in tools_response: 'system_prompt' for tool turns, 'chat_prompt'
for plain chat. This module only stores those strings for the request path; the
CLIENT supplies workspace context per tool turn and never writes prompts to disk.
Empty until delivery completes.

with_response_language_tag(prompt) appends the response-language rule: every final
answer carries a [LANG:xx] tag on its own line at the very top (in tool turns,
right below the "Agentic AI: TASK DONE" marker) so downstream consumers (the
auto-speaker) read the language from FACTS instead of guessing it from diacritics.
"""

import logging
import re

logger = logging.getLogger("COOLEMS.Prompts")

_SYSTEM_PROMPT: str = ""
_CHAT_PROMPT: str = ""

#: Appended to every turn prompt (chat + agentic). The tag rides on the answer
#: text on its own line at the very top; voice-ui.js parses it and forces that
#: language on the TTS. In agentic/tool turns the "Agentic AI: TASK DONE" marker
#: is the first line and the tag sits right below it.
RESPONSE_LANG_RULE = (
    "## RESPONSE LANGUAGE TAG\n"
    "Put the tag [LANG:xx] on its own line at the very top of every final answer "
    "(in agentic/tool turns, right below the 'Agentic AI: TASK DONE' marker line), "
    "where xx is the ISO 639-1 code (two lowercase letters) of the language you "
    "actually wrote the answer in - whatever it is (any language, no fixed "
    "list). Pick the code that is most accurate for the answer's language; do "
    "not worry about whether the current text-to-speech voices support it - "
    "the tag is a fact about the answer and the voices adapt to it over time. "
    "Use the same language as the user's message unless they ask otherwise."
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


def set_system_prompt_from_server(system_prompt: str, chat_prompt: str = "") -> None:
    """Store the SERVER-delivered prompts in memory."""
    global _SYSTEM_PROMPT, _CHAT_PROMPT
    if system_prompt and system_prompt != _SYSTEM_PROMPT:
        _SYSTEM_PROMPT = system_prompt
        logger.info("System prompt from SERVER stored (%d chars)", len(system_prompt))
    if chat_prompt and chat_prompt != _CHAT_PROMPT:
        _CHAT_PROMPT = chat_prompt
        logger.info("Chat prompt from SERVER stored (%d chars)", len(chat_prompt))


def get_system_prompt() -> str:
    """Prompt for tool turns ('' before delivery)."""
    return _SYSTEM_PROMPT


def get_chat_prompt() -> str:
    """Prompt for plain chat turns ('' before delivery)."""
    return _CHAT_PROMPT


def with_workspace_working_root(prompt: str, working_root: str) -> str:
    """Add the same turn-local root that the tools will use, including with older servers."""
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

    Applied to every turn prompt so each final answer carries [LANG:xx] on its
    own line at the very top (in tool turns, below the "Agentic AI: TASK DONE"
    marker); the auto-speaker reads that tag and forces the TTS voice instead of
    guessing the language from diacritics."""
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
    "set_system_prompt_from_server", "get_system_prompt", "get_chat_prompt",
    "with_workspace_working_root", "with_response_language_tag", "RESPONSE_LANG_RULE",
    "with_show_images_rule", "SHOW_IMAGES_RULE",
]
