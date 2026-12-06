"""
COOLEMS SERVER - Just Relay Launcher (Server Root)

Pure relay server — NO intelligence, NO tools, NO logic, NO UI.

Provider modes:
  - coolems_server   → Headless WebSocket brain relay ONLY (port from config.COOLEMS_DIRECT_WS_PORT,
                        overridable with --port / port=NNN). Accepts client connections, forwards to
                        the local LLM backend, streams back.
  - llama            → Same just relay + launches CLIENT as subprocess for local UI use.
                        SERVER stays dumb. CLIENT handles all intelligence locally.
  - strata           → Same relay + CLIENT, local backend = Strata's endpoint.
                        Shorthand for config.SERVER_BACKEND = "strata".
  - deepseek         → Same relay + CLIENT, backend = DeepSeek's hosted API.
                        Shorthand for config.SERVER_BACKEND = "deepseek".
  - openai           → Same relay + CLIENT, backend = OpenAI's hosted API.
                        Shorthand for config.SERVER_BACKEND = "openai".

Local LLM backend (config.SERVER_BACKEND; the relay never spawns Strata, DeepSeek or OpenAI — attach-only):
  - llama     → llama-server, spawned/attached from config/llama_servers.json + llama_node.json
  - strata    → Strata's own inference endpoint (config.STRATA_URL; keys in config/strata_servers.json)
  - deepseek  → DeepSeek hosted API (config.DEEPSEEK_BASE_URL; key in config/deepseek_servers.json)
  - openai    → OpenAI hosted API (config.OPENAI_BASE_URL; key in config/openai_servers.json)

Information flow:
  CLIENT (remote or local) -> SERVER (WebSocket on COOLEMS_DIRECT_WS_PORT) → local LLM backend → back through chain

SERVER does NOTHING except relay. All tool execution, agentic logic, and conversation
management happens on the CLIENT side.

Usage:
  python code.py                              # Auto-detect from config (default: coolems_server)
  python code.py provider=coolems_server      # Headless relay only (no UI)
  python code.py provider=llama               # Relay + launches CLIENT subprocess for local UI
  python code.py provider=strata              # Same, with Strata as the local backend (= SERVER_BACKEND="strata")
  python code.py provider=deepseek            # Same, with DeepSeek's hosted API (= SERVER_BACKEND="deepseek")
  python code.py provider=openai              # Same, with OpenAI's hosted API (= SERVER_BACKEND="openai")
  python code.py --port 9000                  # Override the WebSocket relay port only (CLIENT UI stays on CLIENT_UI_PORT)
"""

import atexit
import asyncio
import logging
import os
import subprocess
import sys

# Interpreter floor: this codebase needs Python 3.12+. Checked before any project
# import so an older interpreter reports this instead of failing with a SyntaxError
# deep inside the provider import chain.
if sys.version_info < (3, 12):
    sys.exit(
        f"COOLEMS needs Python 3.12 or newer - this launcher is running "
        f"{sys.version.split()[0]} ({sys.executable}).\n"
        f"  Recreate the venv:  py -3.12 -m venv \"{os.path.dirname(os.path.abspath(__file__))}\\venv\"\n"
        f"  then:  venv\\Scripts\\activate  and  pip install -r requirements.txt"
    )

from app.logging_config import setup_logging
from app.initialization import init_provider_and_app, resolve_provider_and_url


# ===== Ensure SERVER root is on sys.path (required when running from ROOT venv) =====
_script_dir = os.path.dirname(os.path.abspath(__file__))
if _script_dir not in sys.path:
    sys.path.insert(0, _script_dir)

# == Logging Setup ==
logger = logging.getLogger("COOLEMS")
setup_logging()  # Mode from log=<base|mid|full> CLI arg / env COOLEMS_LOG_MODE / config.LOG_MODE;
# every COOLEMS.* message goes to logs/coolems.log + errors.log under that mode's filter.
# Return value (the COOLEMS logger) intentionally unused here - code.py already holds
# its own logger and every child logger reaches it via logging.getLogger().


def _parse_args():
    """Parse command line arguments.

    Returns:
        Tuple of (provider_arg: str | None, port_arg: int | None).
    """
    provider_arg = None
    port_arg = None

    args = sys.argv[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("provider="):
            provider_arg = arg.split("=", 1)[1].strip().lower()
            i += 1
        elif arg == "--port" and i + 1 < len(args):
            try:
                port_arg = int(args[i + 1])
                i += 2
            except ValueError:
                logger.warning("Invalid --port value, ignoring")
                i += 2
        elif arg.startswith("port="):
            try:
                port_arg = int(arg.split("=", 1)[1])
                i += 1
            except ValueError:
                logger.warning("Invalid port= value, ignoring")
                i += 1
        else:
            i += 1

    return provider_arg, port_arg


def _apply_port_override(port):
    """Apply a CLI --port override to the WebSocket server port (single source of truth)."""
    if port is None:
        return
    import config as cfg
    original = cfg.COOLEMS_DIRECT_WS_PORT
    cfg.COOLEMS_DIRECT_WS_PORT = int(port)
    logger.info("WebSocket port overridden via CLI: %s -> %s", original, cfg.COOLEMS_DIRECT_WS_PORT)


def _log_relay_banner(mode_note, final_api_url):
    """Log the startup banner for a relay run mode (headless or + local CLIENT).

    Reads host/port from the config MODULE via attribute access (not `from ... import`
    value snapshots) so CLI --port overrides applied by _apply_port_override() are
    always reflected — same live values the WS server binds in
    server_provider._run_direct_ws_server(). Log-vs-bind agreement holds by
    construction regardless of call ordering. Review fix: replaces two duplicated
    banner blocks that each bound port snapshots at import time.
    """
    import config as cfg

    logger.info("=" * 60)
    logger.info("COOLEMS Just Relay Server%s Starting", mode_note)
    logger.info("=" * 60)

    logger.info("COOLEMS JUST RELAY SERVER started (no UI, no tools, no logic)")
    backend = getattr(cfg, "SERVER_BACKEND", "llama")
    logger.info("Local LLM Backend: %s (%s)", backend, final_api_url)

    logger.info("Listening for client connections on %s:%s...", cfg.COOLEMS_SERVER_HOST, cfg.COOLEMS_DIRECT_WS_PORT)


async def _run_relay_async(provider_obj, final_api_url):
    """Run the just relay server entirely on asyncio event loop - no threads."""
    _log_relay_banner("", final_api_url)

    # SERVER owns all license logic: check on start + once-per-day re-check, CLIENTs are
    # fed the slim payload over WS frames.
    from app import license_server
    _license_task = license_server.start_license_task()

    try:
        await provider_obj.start_all_servers()
    finally:
        if _license_task is not None and not _license_task.done():
            _license_task.cancel()
        logger.info("Shutting down just relay server...")
        await provider_obj.stop_all_servers()



async def _wait_port_listening(host: str, port: int, timeout: float = 5.0) -> bool:
    """Poll until something accepts TCP connections on host:port (fast-boot).

    Replaces the fixed pre-launch sleep: the relay binds within milliseconds once its
    task runs, so we return as soon as the port answers instead of always paying a
    constant delay. Returns False when the deadline passes without a listener.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=0.25)
            writer.close()
            return True
        except (OSError, asyncio.TimeoutError):
            await asyncio.sleep(0.05)
    return False


async def _wait_client_alive(client_proc, timeout: float = 3.0) -> bool:
    """Wait until the CLIENT process either dies or proves it survived `timeout` seconds.

    Fast-boot version of the old fixed sleep(3): returns the instant Popen exits
    (crash detected immediately) and only waits out the full window when still alive.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while client_proc.poll() is None and loop.time() < deadline:
        await asyncio.sleep(0.1)
    return client_proc.poll() is None


async def _run_relay_with_client_async(provider_obj, final_api_url):
    """Run just relay + launch CLIENT as subprocess for local UI."""
    from config import CLIENT_UI_PORT  # single source of truth (config/config.py); mirrors code_client.py --port default; unrelated to the WS relay port

    _log_relay_banner(" + Local CLIENT", final_api_url)

    # SERVER-side license check on start + once-per-day re-check.
    from app import license_server
    _license_task = license_server.start_license_task()

    # Start relay task
    relay_task = asyncio.create_task(provider_obj.start_all_servers(), name="relay-server")

    # (2026-12 fast-boot) Wait for the relay port to ACTUALLY listen instead of a fixed
    # sleep(2): bind takes ms once the task runs, so this usually costs ~0 s and never
    # races a slow TLS context creation. Falls back to launching anyway after 5 s.
    import config as _cfg_wait
    if not await _wait_port_listening(_cfg_wait.COOLEMS_SERVER_HOST, _cfg_wait.COOLEMS_DIRECT_WS_PORT):
        logger.warning("Relay port %s did not answer within 5 s - launching CLIENT anyway "
                       "(it retries its own connection)", _cfg_wait.COOLEMS_DIRECT_WS_PORT)

    client_script = os.path.join(_script_dir, "CLIENT", "code_client.py")
    venv_python = os.path.join(_script_dir, "CLIENT", "venv", "Scripts", "python.exe")

    if not os.path.exists(venv_python):
        # Fallback to system python if CLIENT venv doesn't exist
        venv_python = sys.executable

    logger.info("Launching local CLIENT from: %s", client_script)
    logger.info("Using Python: %s", venv_python)

    # (2026-11 review fix B5) explicit flag instead of `if 'client_proc' in locals()`:
    # the old cleanup test depended on the name existing, so when Popen itself raised
    # (bad interpreter path, permission error) the finally-block skipped cleanup and
    # the guard was unreadable. client_proc is now always bound (None = never started).
    client_proc = None
    try:
        client_proc = subprocess.Popen(
            [venv_python, client_script, "--port", str(CLIENT_UI_PORT)],
            cwd=os.path.join(_script_dir, "CLIENT"),
            stdout=None,  # Show CLIENT output directly in console
            stderr=None,
        )

        logger.info("Local CLIENT process started (PID: %s)", client_proc.pid)

        # Verify CLIENT is still alive (2026-12 fast-boot: returns immediately on crash,
        # only waits out the window while it stays alive).
        if not await _wait_client_alive(client_proc):
            logger.error(f"CLIENT crashed immediately with code {client_proc.returncode}")
            logger.info("Relay server still running. Start CLIENT manually.")
        else:
            logger.info("Local CLIENT is alive - Open browser at http://127.0.0.1:%s/", CLIENT_UI_PORT)

    except Exception as e:
        logger.error(f"Failed to launch CLIENT subprocess: {e}")
        logger.info("Relay server is still running. Start CLIENT manually with:")
        logger.info("  cd CLIENT && python code_client.py")

    # Run relay task forever (until cancelled)
    try:
        await relay_task
    except asyncio.CancelledError:
        logger.info("Relay task cancelled (shutdown)")
    finally:
        # Clean up CLIENT subprocess
        if client_proc is not None and client_proc.poll() is None:
            logger.info("Stopping local CLIENT process...")
            # (2026-11 review fix B5) On Windows Popen.terminate() == TerminateProcess on
            # THAT pid only: the CLIENT's own children (playwright browser, generate_image
            # runtime subprocesses) survive SERVER shutdown and linger as orphans. Kill the
            # whole process tree via psutil (pinned in requirements.txt); fall back to the
            # plain terminate/kill if psutil is unavailable.
            try:
                import psutil
                proc = psutil.Process(client_proc.pid)
                children = proc.children(recursive=True)
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except psutil.TimeoutExpired:
                    proc.kill()
                for child in children:
                    try:
                        child.kill()
                    except psutil.Error:
                        pass  # already gone - best effort
            except ModuleNotFoundError:
                try:
                    client_proc.terminate()
                    client_proc.wait(timeout=5)
                except Exception:
                    client_proc.kill()
            except Exception as e:
                logger.warning(f"CLIENT process-tree cleanup failed (ignored): {e}")
                try:
                    client_proc.kill()
                except Exception:
                    pass

        if _license_task is not None and not _license_task.done():
            _license_task.cancel()

        await provider_obj.stop_all_servers()


if __name__ == "__main__":
    # 0. Config bootstrap (2026-08-23): create missing config data files from
    # their shipped example templates so a fresh checkout never fails at startup.
    from config.bootstrap import ensure_server_config_files
    _created_configs = ensure_server_config_files()
    if _created_configs:
        logger.info("Config bootstrap created missing file(s): " + ", ".join(_created_configs))
    # 1. Parse arguments FIRST (before any provider-dependent initialization)
    _parsed_provider_arg, port_arg = _parse_args()

    # 2. Determine final provider name and URL
    if _parsed_provider_arg:
        resolved_provider_name = _parsed_provider_arg.lower().strip()
    else:
        import config as cfg
        resolved_provider_name = cfg.PROVIDER.lower().strip()

    # B3 (2026-09-02): validate the provider name up front. A typo like 'llam' used to
    # fall into the relay+CLIENT launch path and only fail later in resolve_provider_and_url()
    # after heavy startup work; reject it here with a clear message instead.
    _VALID_SERVER_PROVIDERS = ("llama", "strata", "deepseek", "openai", "coolems_server")
    if resolved_provider_name not in _VALID_SERVER_PROVIDERS:
        logger.error(
            f"Unknown provider '{resolved_provider_name}'. "
            "Valid providers: 'llama', 'strata', 'deepseek', 'openai', 'coolems_server'."
        )
        sys.exit(2)

    # Track original request to distinguish headless-only from relay+client
    want_local_client = (resolved_provider_name != "coolems_server")

    # Map llama/strata/deepseek/openai → coolems_server so we get the just relay wrapper
    if resolved_provider_name in ("llama", "strata", "deepseek", "openai"):
        # 2026-11: 'provider=strata' / 'provider=deepseek' / 'provider=openai' are shorthand
        # for SERVER_BACKEND="strata" / "deepseek" / "openai" — the relay wrapper is identical, only the
        # engine (and its URL) differs. The CLI is the more specific request, so it
        # overrides config.SERVER_BACKEND; the usual way to pick the engine is still
        # config.SERVER_BACKEND with provider=coolems_server.
        import config as _cfg
        if getattr(_cfg, "SERVER_BACKEND", "llama") != resolved_provider_name:
            _cfg.set_server_backend(resolved_provider_name)
            logger.info(f"provider={resolved_provider_name} overrides config.SERVER_BACKEND "
                        f"-> {resolved_provider_name}")
        final_provider_name = "coolems_server"  # Use CoolemsServerProvider which wraps the backend
        logger.info(f"Using CoolemsServerProvider (just relay + local CLIENT for UI, backend={resolved_provider_name})")
    else:
        final_provider_name = resolved_provider_name

    final_provider_name, final_api_url = resolve_provider_and_url(cli_provider=final_provider_name)

    # 3. Apply CLI port override to the single source of truth (config.COOLEMS_DIRECT_WS_PORT)
    _apply_port_override(port_arg)

    # 4. Initialize provider ONLY (no tool orchestrator, no agent — just relay).
    # (2026-09 threadless refactor): init_provider_and_app() is async now - the boot
    # sequence (LLM launch + health wait) runs in ONE top-level asyncio.run(_boot()) on a
    # single event loop, mirroring what code_client.py does. This is the only asyncio.run
    # for boot; the relay then starts its own loop afterwards and nothing from boot
    # outlives that loop (no lingering tasks/sockets).
    async def _boot():
        return await init_provider_and_app(final_provider_name, final_api_url)

    provider, _, _, MODEL_NAME = asyncio.run(_boot())

    # ===== Cleanup on Exit =====
    atexit.register(lambda: logger.info("COOLEMS Just Relay Server says goodbye. Until next time!"))

    # Dedicated OCR llama-server cleanup (2026-08-27): never leave an orphaned GPU process on exit.
    def _ocr_exit_cleanup():
        try:
            from app.providers.llama import ocr_server_manager
            ocr_server_manager.shutdown_ocr_server()
        except Exception as e:
            logger.warning(f"OCR server cleanup on exit failed (ignored): {e}")

    atexit.register(_ocr_exit_cleanup)

    # ===== Run based on mode =====
    if want_local_client:
        # llama mode: relay + launch CLIENT subprocess for local UI
        try:
            asyncio.run(_run_relay_with_client_async(provider, final_api_url))
        except KeyboardInterrupt:
            logger.info("Just relay server stopped by user (KeyboardInterrupt)")
            sys.exit(130)
    else:
        # coolems_server mode: headless relay ONLY
        try:
            asyncio.run(_run_relay_async(provider, final_api_url))
        except KeyboardInterrupt:
            logger.info("Just relay server stopped by user (KeyboardInterrupt)")
            sys.exit(130)
