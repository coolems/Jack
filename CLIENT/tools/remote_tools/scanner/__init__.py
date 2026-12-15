"""CLIENT-owned tool catalog: scan ``CLIENT/tools/builtin`` and build discovery indexes.

One concern per module:
    scan.py                    builtin_tools_dir / scan_tool_definitions
    extract_tool_ast.py        __tool_description__ -> dict (AST first, text fallback)
    build_def_from_signature.py signature fallback when a tool has no __tool_description__
    catalog.py                 build_tool_catalog / build_category_index (prompt indexes)
    same_package_imports.py    same-folder dependency detection ('from .module import X')
"""

from .catalog import build_category_index, build_tool_catalog
from .same_package_imports import _find_same_package_imports
from .scan import EXCLUDED_TOOL_DIRS, SKIP_FILES, builtin_tools_dir, scan_tool_definitions

__all__ = [
    "EXCLUDED_TOOL_DIRS",
    "SKIP_FILES",
    "builtin_tools_dir",
    "scan_tool_definitions",
    "build_tool_catalog",
    "build_category_index",
    "_find_same_package_imports",
]
