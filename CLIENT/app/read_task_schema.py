"""Native turn-control schema for concurrent workspace reads."""

READ_TOOLS = ("grep", "glob_files", "read_file", "list_files")


def _definition(name, description, properties):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}}


START = _definition("start_background_read",
                    "Start an independent workspace read/search. Continue other work; collect by id before answering.",
                    {"tool": {"type": "string", "enum": list(READ_TOOLS)}, "arguments": {"type": "object"}})
COLLECT = _definition("collect_background_read", "Wait for and consume a workspace read result by id.",
                      {"id": {"type": "string"}})
