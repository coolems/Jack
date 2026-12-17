"""COOLEMS SERVER - launcher (the SERVER copy with its own app UI).

Two run modes:

  default        opens the SERVER app UI (WebView2 window on Windows; on Linux the same
                 UI is served over HTTP by uvicorn on 127.0.0.1:8800 - use --ui-host /
                 --ui-port to change, or tunnel with ssh -L 8800:127.0.0.1:8800 host).
                 The relay starts automatically from the UI unless first-run setup is
                 needed - then the Setup wizard opens instead.
  --headless     relay only, no UI (also accepted: headless=1). Same behaviour the old
                 code.py had: boot provider + start the relay and wait.

Other arguments:
  --auto                                  install anything missing without asking (llama.cpp
                                          binaries, best model for this machine, OCR model,
                                          provider configs, admin API key + profiles, license),
                                          set the chosen provider to auto_start (so the boot
                                          brings the relay + provider model server up) and
                                          then start normally; anything already present is
                                          left untouched. The admin client (email
                                          admin@localhost + its API key) is logged.
  provider=local|deepseek|openai|dynamic  shorthand for SERVER_BACKEND=<name> (legacy
                                          provider=llama|strata mean local)
  provider=coolems_server                 explicit relay mode (same as default)
  --port N / port=N                       override the WS relay port (COOLEMS_DIRECT_WS_PORT)
  --ui-host HOST / ui-host=HOST           UI HTTP bind host (Linux, default 127.0.0.1)
  --ui-port N / ui-port=N                 UI HTTP port (Linux, default 8800)
  log=min|med|full                        log verbosity (same as env COOLEMS_LOG_MODE)
  --help, -h                              show this help and exit

First-run init is no longer a separate step: the Server UI Setup wizard runs the whole
download + config wiring the first time the server starts (or `--auto` does it silently).
"""

import asyncio
import atexit
import logging
import os
import sys

# Interpreter floor: this codebase needs Python 3.12+. Checked before any project import.
if sys.version_info < (3, 12):
    sys.exit(
        f"COOLEMS SERVER needs Python 3.12 or newer - this launcher is running "
        f"{sys.version.split()[0]} ({sys.executable}).\n"
        f"  Recreate the venv:  python -m venv \"{os.path.dirname(os.path.abspath(__file__))}/venv\"\n"
        f"  then:  pip install -r requirements.txt"
    )

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)
os.chdir(_SERVER_DIR)

from app.logging_config import setup_logging  # noqa: E402

logger = logging.getLogger("COOLEMS")

_VALID_PROVIDERS = ("local", "deepseek", "openai", "dynamic", "coolems_server")


def _parse_args(argv=None) -> dict:
    """Parse the CLI. Returns {provider, port, headless, auto, help, ui_host, ui_port}."""
    args = list(sys.argv[1:] if argv is None else argv)
    out = {"provider": None, "port": None, "headless": False, "auto": False, "help": False,
           "ui_host": None, "ui_port": None}
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("provider="):
            out["provider"] = arg.split("=", 1)[1].strip().lower()
        elif arg == "--headless" or arg == "headless=1" or arg == "headless=true":
            out["headless"] = True
        elif arg == "--auto" or arg == "auto=1" or arg == "auto=true":
            out["auto"] = True
        elif arg in ("--help", "-h", "/?"):
            out["help"] = True
        elif arg == "--port" and i + 1 < len(args):
            try:
                out["port"] = int(args[i + 1])
            except ValueError:
                logger.warning("Invalid --port value, ignoring")
            i += 2
            continue
        elif arg.startswith("port="):
            try:
                out["port"] = int(arg.split("=", 1)[1])
            except ValueError:
                logger.warning("Invalid port= value, ignoring")
        elif arg == "--ui-host" and i + 1 < len(args):
            out["ui_host"] = args[i + 1].strip()
            i += 2
            continue
        elif arg.startswith("ui-host="):
            out["ui_host"] = arg.split("=", 1)[1].strip()
        elif arg == "--ui-port" and i + 1 < len(args):
            try:
                out["ui_port"] = int(args[i + 1])
            except ValueError:
                logger.warning("Invalid --ui-port value, ignoring")
            i += 2
            continue
        elif arg.startswith("ui-port="):
            try:
                out["ui_port"] = int(arg.split("=", 1)[1])
            except ValueError:
                logger.warning("Invalid ui-port= value, ignoring")
        i += 1
    return out


def _apply_port_override(port) -> None:
    """Apply a CLI --port override to the WS relay port (single source of truth)."""
    if port is None:
        return
    import config as cfg
    original = cfg.COOLEMS_DIRECT_WS_PORT
    cfg.COOLEMS_DIRECT_WS_PORT = int(port)
    logger.info("WebSocket port overridden via CLI: %s -> %s", original, cfg.COOLEMS_DIRECT_WS_PORT)


def _apply_provider_arg(provider_arg) -> None:
    """provider=local|deepseek|openai|dynamic is shorthand for SERVER_BACKEND=<name>.

    Legacy provider=llama|strata are accepted and normalized to local.
    """
    if not provider_arg:
        return
    provider_arg = {"llama": "local", "strata": "local"}.get(provider_arg, provider_arg)
    if provider_arg not in _VALID_PROVIDERS:
        logger.error("Unknown provider '%s'. Valid: %s", provider_arg,
                     ", ".join(_VALID_PROVIDERS))
        sys.exit(2)
    if provider_arg in ("local", "deepseek", "openai", "dynamic"):
        import config as cfg
        if cfg.normalize_server_backend(getattr(cfg, "SERVER_BACKEND", "local")) != provider_arg:
            cfg.set_server_backend(provider_arg)
            logger.info("provider=%s overrides config.SERVER_BACKEND -> %s",
                        provider_arg, provider_arg)


def _register_exit_cleanup() -> None:
    """atexit hooks: goodbye line + dedicated OCR llama-server cleanup."""
    atexit.register(lambda: logger.info("COOLEMS SERVER says goodbye. Until next time!"))

    def _ocr_exit_cleanup():
        try:
            from app.providers.llama import ocr_server_manager
            ocr_server_manager.shutdown_ocr_server()
        except Exception as e:  # noqa: BLE001 - cleanup must never raise
            logger.warning(f"OCR server cleanup on exit failed (ignored): {e}")

    atexit.register(_ocr_exit_cleanup)


async def run_headless_async() -> None:
    """Headless mode: boot the provider and run the relay until cancelled."""
    from app.logging_config import lifecycle
    from app.initialization import init_provider_and_app, resolve_provider_and_url
    import config as cfg

    provider_name, api_url = resolve_provider_and_url(cli_provider="coolems_server")
    lifecycle(logger, "COOLEMS SERVER headless starting (backend=%s at %s, listening on %s:%s)",
              getattr(cfg, "SERVER_BACKEND", "llama"), api_url,
              cfg.COOLEMS_SERVER_HOST, cfg.COOLEMS_DIRECT_WS_PORT)

    # First-run warning: without a real API key no CLIENT can authenticate.
    try:
        from utils.init_setup import steps as st
        if not st.has_real_api_key():
            logger.warning("[SETUP] no API key configured yet - run the SERVER UI once "
                           "(python code.py) to complete the first-run setup")
    except Exception:  # noqa: BLE001 - never fail headless boot on the check
        pass

    provider, _, _, _ = await init_provider_and_app(provider_name, api_url)

    from app import license_server
    license_task = license_server.start_license_task()
    from app.server_ui.provider_supervisor import get_supervisor
    supervisor = get_supervisor()
    supervisor.start()               # Auto start providers (local provider configs)
    try:
        await provider.start_all_servers()
    finally:
        supervisor.stop()
        if license_task is not None and not license_task.done():
            license_task.cancel()
        logger.info("Shutting down just relay server...")
        await provider.stop_all_servers()


def main(argv=None) -> int:
    args = _parse_args(argv)
    if args["help"]:
        print(__doc__)
        return 0
    setup_logging()

    from config.bootstrap import ensure_server_config_files
    created = ensure_server_config_files()
    if created:
        logger.info("Config bootstrap created missing file(s): " + ", ".join(created))

    from app.client_dist.version import refresh_client_version
    try:
        refresh_client_version()
    except Exception as e:  # noqa: BLE001 - no CLIENT folder distributed -> informational
        logger.debug("client version refresh skipped: %s", e)

    _apply_provider_arg(args["provider"])
    _apply_port_override(args["port"])
    _register_exit_cleanup()

    if args["auto"]:
        # --auto: install every missing piece (binaries, model, OCR, providers, API key,
        # profiles, license) without asking, then start normally.
        try:
            from utils.init_setup.auto import run_auto_setup
            res = run_auto_setup()
            logger.info("[AUTO] provisioning done - fixed: %s | kept: %s",
                        ", ".join(res["actions"]) or "nothing",
                        ", ".join(res["kept"]) or "nothing")
        except Exception as e:  # noqa: BLE001 - the server must still try to start
            logger.error("[AUTO] provisioning failed: %s", e)

    if args["headless"]:
        try:
            asyncio.run(run_headless_async())
        except KeyboardInterrupt:
            logger.info("Just relay server stopped by user (KeyboardInterrupt)")
            return 130
        return 0

    from desktop import start_ui
    return start_ui(ui_host=args["ui_host"], ui_port=args["ui_port"])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        logger.info("SERVER stopped by user (KeyboardInterrupt)")
        sys.exit(130)
