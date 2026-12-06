"""Compact tool discovery indexes shipped to the CLIENT.

Two indexes, both plain text, both cheap enough to sit in the prompt:

    build_category_index()  category -> tool names + one-line purposes. This is the
                            discovery index the model reads FIRST: it decides which
                            category it needs and asks for it with request_tools.
    build_tool_catalog()    the same information grouped by folder, kept for the
                            CLIENT-local hints block appended to the catalog.

The full JSON schema of every tool costs ~12K tokens on every provider call; these
indexes cost ~1K and let the model pull only what it needs.
"""


def build_category_index(definitions, categories):
    """Build the category discovery index (category -> tools with purposes).

    One ``## <folder>`` heading per tool folder (first-seen order), then one
    ``- name — purpose`` line per tool. Returns '' when there are no tools.
    """
    if not definitions:
        return ""

    ordered_folders = []
    for d in definitions:
        name = d.get("function", {}).get("name", "")
        folder = categories.get(name)
        if folder and folder not in ordered_folders:
            ordered_folders.append(folder)

    grouped = {}
    for d in definitions:
        name = d.get("function", {}).get("name", "")
        folder = categories.get(name) or "tools"
        grouped.setdefault(folder, []).append(
            (name, _first_line(d.get("function", {}).get("description", "")))
        )

    lines = [
        "Tool categories (call request_tools with a category name to load that "
        "category's tools with their descriptions):"
    ]
    for folder in ordered_folders:
        entries = sorted(grouped.get(folder, []), key=lambda e: e[0])
        lines.append(f"\n## {folder}")
        for name, purpose in entries:
            lines.append(f"- {name} — {purpose}" if purpose else f"- {name}")
    return "\n".join(lines)


def build_tool_catalog(definitions, categories):
    """Build a grouped text catalog from role-filtered definitions + category map.

    One ``## <folder>`` heading per tool folder (in first-seen order), then one
    ``- name — purpose`` line per tool. The purpose is the first line of the tool's
    description. Returns a plain string; '' when there are no tools.
    """
    if not definitions:
        return ""

    ordered_folders = []
    for d in definitions:
        name = d.get("function", {}).get("name", "")
        folder = categories.get(name)
        if folder and folder not in ordered_folders:
            ordered_folders.append(folder)

    grouped = {}
    for d in definitions:
        name = d.get("function", {}).get("name", "")
        folder = categories.get(name) or "tools"
        grouped.setdefault(folder, []).append(
            (name, d.get("function", {}).get("description", ""))
        )

    lines = [
        "Tools available on request (call request_tools with their names to load the full schema):"
    ]
    for folder in ordered_folders:
        entries = sorted(grouped.get(folder, []), key=lambda e: e[0])
        lines.append(f"\n## {folder}")
        for name, desc in entries:
            purpose = _first_line(desc)
            lines.append(f"- {name} — {purpose}" if purpose else f"- {name}")
    return "\n".join(lines)


def _first_line(description):
    """First non-empty line of a tool description, trimmed to a compact purpose."""
    text = (description or "").strip()
    if not text:
        return ""
    line = text.split("\n", 1)[0].strip()
    if len(line) > 160:
        line = line[:157].rstrip() + "..."
    return line
