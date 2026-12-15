"""Public surface of the tool loader package (imported by orchestrator/tools/logic):

    from tools.remote_tools.loader import DynamicModuleLoader, ToolCompilationError

Internal layout, one concern per module:

    errors           ToolCompilationError + subclasses   -- non-retryable compile failures
    policy           ALLOWED_TOOL_IMPORTS / _CALLS       -- auditable per-tool trust table
    ast_guard        SandboxedASTChecker                 -- AST security validation
    source_transform transform_tool_source pipeline      -- import rewrites for exec
    shared_modules   install_shared_modules              -- sys.modules installation
    globals_builder  exec-globals assembly               -- symbols/config/shared_deps
    loader           DynamicModuleLoader                 -- stateful public facade

tools/remote_tools/dynamic_loader.py re-exports from here so existing import paths work.
"""

from .errors import LoaderError, SourceValidationError, ToolCompilationError
from .policy import ALLOWED_TOOL_CALLS, ALLOWED_TOOL_IMPORTS
from .ast_guard import SandboxedASTChecker, validate_source_code
from .source_transform import transform_tool_source
from .shared_modules import install_shared_modules as install_shared_modules_impl
from .globals_builder import build_tool_exec_globals, install_shared_deps
from .loader import DynamicModuleLoader

__all__ = [
    # Public facade + errors (the only names other modules import)
    "DynamicModuleLoader",
    "ToolCompilationError",
    "SourceValidationError",
    "LoaderError",
    # Policy / guard internals (exposed for tests & debugging)
    "ALLOWED_TOOL_CALLS",
    "ALLOWED_TOOL_IMPORTS",
    "SandboxedASTChecker",
    "validate_source_code",
    # Transformation + installation internals (exposed for unit testing)
    "transform_tool_source",
    "install_shared_modules_impl",
    "build_tool_exec_globals",
    "install_shared_deps",
]
