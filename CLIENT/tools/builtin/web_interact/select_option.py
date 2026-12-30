"""Select option function - chooses an <option> in a <select> by selector"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "select_option",
        "description": "Select one <option> in a <select> element by CSS selector. Provide exactly one of value, label, or index. Never submits a form.",
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "CSS or Playwright selector for the <select> element."},
                "value": {"type": "string", "description": "The option's value attribute."},
                "label": {"type": "string", "description": "The option's visible label text."},
                "index": {"type": "integer", "description": "Zero-based index of the option."},
                "timeout": {"type": "integer", "description": "Max wait ms for the element.", "default": 5000}
            },
            "required": ["selector"]
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def select_option(selector: str, value: str = None, label: str = None,
                        index: int = None, timeout: int = 5000) -> str:
    """Select an option in the <select> matching *selector*."""
    if sum(1 for criterion in (value, label, index) if criterion is not None) != 1:
        return "❌ Provide exactly one of value, label, or index."
    from .ensure_connected import ensure_connected
    from .shared_instance import get_web_interact

    if not await ensure_connected():
        return "❌ Not connected to Chrome."

    from .shared_instance import ensure_page
    await ensure_page()  # self-heal: re-acquire or create a live page
    wi = get_web_interact()
    if not wi or wi.page is None:
        return "❌ No page available."
    kwargs = {"timeout": timeout}
    if value is not None:
        kwargs["value"] = value
    if label is not None:
        kwargs["label"] = label
    if index is not None:
        kwargs["index"] = index
    try:
        await wi.page.locator(selector).select_option(**kwargs)
        return f"✅ Selected option in: {selector}"
    except Exception as e:
        return f"❌ Select option failed: {str(e)}"
