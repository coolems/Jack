"""DynamicModuleLoader -- the public facade for compiling the CLIENT's builtin tool code.

All tool source lives on the CLIENT (``CLIENT/tools/builtin``); nothing is delivered over
the wire. This class owns the loader state (installed-shared-modules flag, shared sources
kept for re-install, config constants) and delegates each concern to a focused module in
this package:

  errors           ToolCompilationError (+ subclasses)   -- non-retryable compile failures
  policy           per-tool import/call allowlists       -- the auditable trust table
  ast_guard        AST security validation               -- runs BEFORE anything is exec'd
  source_transform tool-source rewrite pipeline          -- imports -> injected-symbol refs
  shared_modules   sys.modules installation of shared code (utils, path_guard, web_interact)
  globals_builder  exec-globals assembly + shared_deps install

Fail-closed semantics are the contract: a source (tool or same-package dep) that fails the
AST guard is never exec'd.
"""

import logging
from typing import Any, Callable, Dict, Optional

from .errors import ToolCompilationError
from .ast_guard import validate_source_code
from .source_transform import transform_tool_source
from .shared_modules import install_shared_modules as _install_shared_modules_impl
from .globals_builder import (
    build_tool_exec_globals,
    extract_tool_function,
    inject_config_constants,
    install_shared_deps,
    _same_package_dep_names,
)

logger = logging.getLogger(__name__)


class DynamicModuleLoader:
    """Compiles builtin tool modules with security checks.

    Typical lifecycle (driven by RemoteToolOrchestrator):

        loader.set_config_constants(constants)
        loader.install_shared_modules(shared_sources)
        func = loader.compile_tool(name, source, shared_deps=..., config_constants=...,
                                   tool_manifest=...)
    """

    def __init__(self):
        """Initialize the dynamic module loader.

        The working root is NOT stored here - each workspace's folder lives in its own
        conversations.working_root DB row; agentic_mode() publishes the active turn's value.
        """
        self._compiled_tools: Dict[str, Callable[..., Any]] = {}
        self._modules_installed = False
        self._shared_sources: Dict[str, str] = {}
        # Config constants injected into tool globals -- used to rewrite 'from config import X'
        # lines in shared modules at install time (e.g. a tool's MODEL_NAME).
        self._config_constants: Dict[str, Any] = {}

    # ------------------------------------------------------------------ state

    def set_config_constants(self, constants: dict) -> None:
        """Store config constants for shared-module installation.

        Called by RemoteToolOrchestrator BEFORE install_shared_modules() so that
        modules referencing config names at module level can exec cleanly.
        """
        self._config_constants = dict(constants) if constants else {}

    # ------------------------------------------------------------- installation

    def install_shared_modules(self, sources: Dict[str, str]) -> bool:
        """Install shared utility modules for tool execution.
        Creates proper namespace package structure in sys.modules so that Python's
        import machinery can resolve 'from tools.utils import X' etc. Subpackage keys use
        dot notation ('web_interact.shared_instance'); parents are always installed first.
        """
        success = _install_shared_modules_impl(
            sources,
            config_constants=self._config_constants,
        )

        if success:
            self._modules_installed = True
            # Store sources for potential re-install after clear.
            self._shared_sources = dict(sources)

        return success

    # ------------------------------------------------------------------ compile

    def compile_tool(self, tool_name: str, source_code: str, shared_deps: dict = None,
                     config_constants: dict = None,
                     tool_manifest: Optional[dict] = None) -> Callable[..., Any]:
        """Compile a single tool from its builtin source and return the callable function."""
        # 1. Validate source via AST analysis (with tool-specific allowlist).
        errors = validate_source_code(source_code, tool_name)
        if errors:
            raise ToolCompilationError(
                f"Source validation failed for '{tool_name}': " + "; ".join(errors)
            )

        # 2. Ensure shared modules are available before compiling any tool.
        if not self._modules_installed:
            logger.warning("Loader: shared modules not installed, attempting auto-install")
            if self._shared_sources:
                self.install_shared_modules(self._shared_sources)

        # 3. Transform source code for exec() context (handle relative + absolute imports).
        transformed_source = transform_tool_source(source_code, tool_name)

        # 4-5. Build execution globals with proper module context + config constants.
        exec_globals = build_tool_exec_globals(tool_name)
        inject_config_constants(exec_globals, config_constants)
        if config_constants:
            logger.debug("Loader: injected %d config constants for tool '%s'",
                         len(config_constants), tool_name)

        # 5b. Self-unpacking tools: inject the tool manifest so _active_manifest() inside
        #     the tool prefers it over its in-file fallback dict.
        if isinstance(tool_manifest, dict) and tool_manifest.get("runtime_name"):
            exec_globals["TOOL_MANIFEST"] = tool_manifest

        # 6. Install shared_deps BEFORE exec'ing the tool (their symbols are what its
        #    rewritten same-package assignments resolve against). Each dep passes the same
        #    AST guard as the tool source, under the tool's own policy.
        _installed_count, failed_deps = install_shared_deps(
            tool_name, shared_deps, exec_globals, config_constants)

        # 6b. REQUIRED-DEP GATE (fail-loud): the source_transform pipeline neutralizes
        #     'from .module import X' lines to 'pass', so a dep that failed to install does
        #     NOT break compilation -- it breaks every CALL with NameError. If the tool
        #     actually imports one of the failed modules, fail HERE with an actionable message.
        if failed_deps:
            required = set(_same_package_dep_names(source_code)) & set((shared_deps or {}).keys())
            missing_required = [d for d in failed_deps if d.split(':', 1)[0] in required]
            if missing_required:
                raise ToolCompilationError(
                    f"Shared dependency install failed for tool '{tool_name}': "
                    + "; ".join(missing_required)
                    + " -- the tool source imports this module, so it cannot run without it. "
                      "(The dep was rejected by the AST guard or raised during exec; "
                       "fix the dep file in CLIENT/tools/builtin or its policy row in "
                       "loader/policy.py.)"
                )

        # 7. Execute the transformed source to define the tool function.
        try:
            exec(transformed_source, exec_globals)
        except Exception as e:
            logger.error("Loader: compilation failed for '%s': %s", tool_name, e)
            raise ToolCompilationError(
                f"Compilation failed for tool '{tool_name}': '{e}'"
            )

        # 8. Extract the main function (named after the tool).
        try:
            func = extract_tool_function(tool_name, exec_globals)
        except LookupError as e:
            raise ToolCompilationError(str(e)) from None

        # 9. Cache the compiled function.
        self._compiled_tools[tool_name] = func
        logger.debug("Loader: compiled and cached tool '%s'", tool_name)
        return func
