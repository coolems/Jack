"""Per-tool security policy for the builtin-tool sandbox (AST guard).

The AST guard (ast_guard.py) blocks dangerous modules and calls BY DEFAULT.
These allowlists are the explicit, auditable exceptions -- one entry per tool
that legitimately needs a "dangerous" capability. Keep this table small: every
row here is an intentional trust decision, not an accident.
"""

# Tool-specific allowlist for imports that are safe in context.
# Maps tool name -> set of top-level module names the tool may import.
ALLOWED_TOOL_IMPORTS: dict[str, set[str]] = {
    "move_file": {"shutil"},
    "browser_screenshot": {"ctypes"},
    "fetch_url": {"socket"},
    # Tools that legitimately use subprocess (safe args only)
    # python_exec: tempfile.mkdtemp creates the per-run OUT-OF-SANDBOX consent decision
    # mailbox (JACK_PYEXEC_DEC_DIR) so sandboxed code cannot forge its own approvals;
    # shutil.rmtree removes it when the run ends. Both touch only this tool's own temp dir.
    "python_exec": {"subprocess", "tempfile", "shutil"},
    "git_clone": {"subprocess"},
    "run_tests": {"subprocess", "tempfile"},
    # generate_image: subprocess runs its own venv worker; shutil (2026-09-12) does the
    # one-time move of a pre-upgrade model cache from the default user HF location into
    # <runtime_dir>/hf_cache - it only ever touches this tool's own folders, never user files.
    "generate_image": {"subprocess", "shutil"},
    # connect: BETA auto-start launches a FRESH debug-mode Chrome window via
    # subprocess.Popen with a fixed argument list (dedicated --user-data-dir so it
    # always opens as a separate window and binds the port cleanly). The 2026-09-10
    # rewrite had ALSO allowlisted 'socket' + subprocess.run for an inline CDP-repair
    # block; that repair logic taskkill'd the user's browser (the "closed my UI"
    # incident) and was REMOVED on 2026-09-11. The entry is back to the minimal BETA
    # surface: subprocess only, Popen with fixed args. If a future rewrite needs more,
    # it must be an explicit new row here -- not an accident.
    "connect": {"subprocess"},
    # grep / glob_files (2026-11-06): ripgrep search engine. subprocess.run spawns the
    # PINNED, sha256-verified rg binary with a PLAIN argv vector -- never shell=True and
    # never a command string, so a search pattern can never inject a command. '--no-config'
    # is always prepended so a stray RIPGREP_CONFIG_PATH / rg.conf beside the binary cannot
    # inject a --pre preprocessor. shutil is NOT needed here (the tarball unpack lives in
    # _rg_runtime.py, which uses urllib/tarfile/hashlib - none of them blocklisted).
    "grep": {"subprocess"},
    "glob_files": {"subprocess"},
    # download_file (2026-12-15): its same-package dep download_jobs_utils manages the
    # detached background download worker -- Popen spawns [sys.executable, script, --db]
    # (fixed argv, no shell) and run() taskkills a stale worker by PID on Windows.
    "download_file": {"subprocess"},
    # scan_files (2026-12-31): pure-Python bulk scan. subprocess.run spawns N worker
    # processes of [sys.executable, "-c", WORKER_SOURCE] -- a fixed argv, no shell; the
    # file paths travel as JSON on stdin, never in argv. No other subprocess surface.
    "scan_files": {"subprocess"},
}

# computer_use (2026-12-15): each cua_* tool is a thin wrapper over the shared Windows
# desktop layer, shipped as same-folder deps (_desktop_win, _desktop_input,
# _desktop_uia, _desktop_gdi). Those deps drive Win32 through ctypes (SendInput, UI
# Automation, GDI screen capture); deps are validated with the TOOL's own policy, so
# every cua_* tool allows ctypes. Calls need no row: the call guard only covers os/
# subprocess process spawns.
_CUA_TOOLS = (
    "cua_capabilities", "cua_click", "cua_drag", "cua_get_app", "cua_get_state", "cua_hover",
    "cua_list_apps", "cua_list_windows", "cua_paste", "cua_perform_action", "cua_press_key",
    "cua_screenshot", "cua_scroll", "cua_select_text", "cua_show_window", "cua_type_text",
)
for _cua_tool in _CUA_TOOLS:
    ALLOWED_TOOL_IMPORTS.setdefault(_cua_tool, set()).add("ctypes")

# Tool-specific allowlist for dangerous function calls.
# Maps tool name -> set of 'module.function' call targets the tool may invoke.
ALLOWED_TOOL_CALLS: dict[str, set[str]] = {
    # python_exec: subprocess.run (legacy path) + subprocess.Popen (2026-09-17 macOS
    # hang fix): the bare run() was replaced by a manual Popen loop so stdin can be fed
    # from a dedicated thread, stdout/stderr are drained continuously (no pipe-fill
    # deadlock), a 10s heartbeat is logged while the child runs, and on timeout the
    # WHOLE process group is killed (POSIX start_new_session + killpg). The runtime
    # sandbox in _sandbox_bootstrap.py still restricts WHAT may be spawned (shells,
    # interpreters and network tools are denied at exec time) -- this row only unblocks
    # the static source-validation layer that was rejecting the tool's own code at load.
    "python_exec": {"subprocess.run", "subprocess.Popen"},
    "git_clone": {"subprocess.run"},
    "run_tests": {"subprocess.run"},
    "generate_image": {"subprocess.run"},
    # connect: Popen launches chrome.exe with the debug port (BETA launch logic).
    # NO subprocess.run -- process inspection/kill was part of the removed 2026-09-10
    # repair path and must not come back without a deliberate policy change.
    "connect": {"subprocess.Popen"},
    # grep / glob_files: subprocess.run of the verified rg binary with a fixed argv vector
    # (see the import rows above). NO Popen, NO shell, NO process inspection/kill.
    "grep": {"subprocess.run"},
    "glob_files": {"subprocess.run"},
    # download_file: run() taskkills a stale worker by PID (taskkill /PID <pid> /F);
    # Popen spawns the detached download worker (fixed [sys.executable, -u, script, --db]
    # argv, no shell). Both live in the same-package dep download_jobs_utils.
    "download_file": {"subprocess.run", "subprocess.Popen"},
    # scan_files: subprocess.run only - one worker process per round-robin chunk of the
    # path list (fixed argv [sys.executable, "-c", WORKER_SOURCE]; no shell, no Popen).
    "scan_files": {"subprocess.run"},
}


def allowed_imports_for(tool_name: str | None) -> set[str]:
    """Return the import allowlist for *tool_name* (empty set = nothing extra allowed)."""
    if tool_name and tool_name in ALLOWED_TOOL_IMPORTS:
        return ALLOWED_TOOL_IMPORTS[tool_name]
    return set()


def allowed_calls_for(tool_name: str | None) -> set[str]:
    """Return the call allowlist for *tool_name* (empty set = nothing extra allowed)."""
    if tool_name and tool_name in ALLOWED_TOOL_CALLS:
        return ALLOWED_TOOL_CALLS[tool_name]
    return set()
