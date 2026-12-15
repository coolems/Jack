"""Shared constants for the tool scanner package."""

EXCLUDED_TOOL_DIRS = {'__pycache__'}

# (2026-12-15 L4) 'tool_orchestrator' was removed from this set: the dead legacy
# orchestrator file itself is deleted (tools/tool_orchestrator.py).
SKIP_FILES = {'shared_browser', 'tool_detection', 'image_worker', 'test'}
