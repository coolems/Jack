"""In-memory tool cache — definitions, categories and compiled callables.

All tool code lives on the CLIENT (``CLIENT/tools/builtin``); the cache only holds what
the SERVER's policy payload selected (definitions + category maps) and the functions
compiled from local disk.
"""

import logging
from typing import Any, Dict, List, Optional


logger = logging.getLogger("COOLEMS.Tools.Remote.Cache")


class ToolCache:
    """Pure in-memory cache for builtin tools. No disk persistence.

    Layers:
      1. definitions   — __tool_description__ dicts sent to the LLM (filtered to allowed_tools)
      2. compiled      — live callable function objects (compiled from the local source)
    """

    def __init__(self, max_entries: int = 100):
        """Create an empty cache. *max_entries* bounds the compiled layer (LRU eviction)."""
        self.max_entries = max_entries
        self._definitions: List[Dict] = []
        self._allowed_tools: Optional[List[str]] = None
        self._categories: Dict[str, str] = {}  # tool name -> builtin folder
        self._catalog: str = ""                 # compact grouped text index for the prompt
        self._category_index: str = ""          # category -> tools discovery index
        self._compiled: Dict[str, Any] = {}     # name -> callable function

    # --- Definitions (set once from the SERVER policy payload) ---

    def set_definitions(self, definitions: List[Dict], allowed_tools: Optional[List[str]] = None):
        """Store the definitions selected by the allowed_tools policy list."""
        self._definitions = definitions
        self._allowed_tools = allowed_tools
        logger.info(f"Cache: {len(definitions)} definitions stored, allowed={allowed_tools}")

    def get_definitions(self) -> List[Dict]:
        """Return a copy of the tool definition dicts (safe to iterate/mutate)."""
        return list(self._definitions)

    def get_allowed_tools(self) -> Optional[List[str]]:
        """Explicit allowed tool names from the SERVER policy (None = not installed yet)."""
        return self._allowed_tools

    def set_categories(self, categories: Dict[str, str]):
        """Store the tool name -> builtin folder map."""
        self._categories = dict(categories or {})
        logger.info(f"Cache: {len(self._categories)} tool categories stored")

    def get_categories(self) -> Dict[str, str]:
        """Tool name -> builtin folder map (empty when not built yet)."""
        return dict(self._categories)

    def set_catalog(self, catalog: str):
        """Store the compact tool catalog (prompt discovery index)."""
        self._catalog = catalog or ""
        logger.info(f"Cache: tool catalog stored ({len(self._catalog)} chars)")

    def get_catalog(self) -> str:
        """Compact grouped tool index ('' when not built yet)."""
        return self._catalog

    def set_category_index(self, index: str):
        """Store the category discovery index (category -> tools)."""
        self._category_index = index or ""
        logger.info(f"Cache: category index stored ({len(self._category_index)} chars)")

    def get_category_index(self) -> str:
        """Category discovery index ('' when not built yet)."""
        return self._category_index

    # --- Compiled functions (built from the local source) ---

    def has_compiled(self, name: str) -> bool:
        """True if a live callable for *name* is already built."""
        return name in self._compiled

    def set_compiled(self, name: str, func: Any):
        """Store a compiled callable; evicts the oldest entry when full."""
        if len(self._compiled) >= self.max_entries:
            oldest = next(iter(self._compiled))
            del self._compiled[oldest]
        self._compiled[name] = func

    def get_compiled(self, name: str) -> Optional[Any]:
        """Compiled callable for *name*, or None when not built yet."""
        return self._compiled.get(name)

    # --- Utility ---

    def clear_all(self):
        """Clear everything (manual reset)."""
        self._definitions.clear()
        self._allowed_tools = None
        self._categories.clear()
        self._catalog = ""
        self._category_index = ""
        self._compiled.clear()
        logger.info("Cache: cleared all entries")

    def summary(self) -> Dict:
        """Compact cache statistics dict (used in logs/debug endpoints)."""
        return {
            "definitions": len(self._definitions),
            "compiled_entries": len(self._compiled),
            "allowed_tools": self._allowed_tools,
            "categories": len(self._categories),
            "catalog_chars": len(self._catalog),
            "category_index_chars": len(self._category_index),
        }
