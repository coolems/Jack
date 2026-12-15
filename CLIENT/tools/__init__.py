"""CLIENT tools package.

All tool code lives on this machine:
  tools/builtin/       the builtin tools (one folder per category) + shared modules
  tools/remote_tools/  catalog scanner, loader (AST guard + policy), orchestrator
  tools/local_*        CLIENT-local seams (ask_user_question, MCP)

The SERVER ships policy only (allowed tool names, python_exec blocked-libs); the tool
catalog is scanned from tools/builtin and each tool is compiled from its local source
on first use by RemoteToolOrchestrator.
"""

from .remote_tools import RemoteToolOrchestrator, ToolCache, ToolFetcher
from .remote_tools.dynamic_loader import DynamicModuleLoader, ToolCompilationError

__all__ = [
    "RemoteToolOrchestrator",
    "ToolCache",
    "ToolFetcher",
    "DynamicModuleLoader",
    "ToolCompilationError",
]
