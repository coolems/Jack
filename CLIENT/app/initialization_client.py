"""Shared provider initialization for COOLEMS CLIENT (client-side only).

CLIENT supports only the 'coolems_client' provider (WebSocket to SERVER); direct LLM
access is BLOCKED - every request goes through the SERVER relay.

BOOT ORDER: bootstrap_framework() fetches the SERVER's tool policy (allowed_tools,
role, blocked-libs) over a raw WebSocket, RemoteToolOrchestrator.install_from_response()
builds the local tool catalog from CLIENT/tools/builtin filtered to that policy, then
get_provider() builds the provider and the agent reads CLIENT/app/dna. While the SERVER
is still booting the fetch waits (BOOTSTRAP_MAX_WAIT_SEC); a failure after that budget
is fatal. All code (tools, prompts, DNA, provider contract) is local to the CLIENT.
"""

import logging

from client_config import PROVIDER_DEFAULT_TIMEOUT, DB_PATH
import client_config as config  # module alias: allows reassigning config.MODEL_NAME after SERVER health check
from app.providers import get_provider
from app.provider_manager import ProviderManager
from app.logging_config import lifecycle

logger = logging.getLogger("COOLEMS.Initialization")


async def _fetch_and_install_from_server() -> tuple:
    """Step 1+2 of boot: fetch the tool POLICY from the SERVER and build the local catalog.

    Returns (policy response, tool_orchestrator). bootstrap_framework() waits for a
    still-booting SERVER (time budget: BOOTSTRAP_MAX_WAIT_SEC in client_config/config.py)
    and returns the tools_response policy payload. An explicit ``allowed_tools`` list is
    required; an empty list is valid (chat-only profile, zero tools).
    """
    from app.providers.bootstrap import bootstrap_framework
    from tools.remote_tools import RemoteToolOrchestrator

    # 1) Raw WS fetch (config values only — no provider class exists yet).
    response = await bootstrap_framework()
    if not isinstance(response, dict):
        raise RuntimeError(
            "CLIENT cannot start - the SERVER did not answer the tool policy request. "
            "Start the COOLEMS SERVER first (code.py in the server root folder) and make sure "
            "its address/port match CLIENT config settings.json, then restart the CLIENT."
        )
    if response.get("error"):
        raise RuntimeError(
            f"CLIENT cannot start - SERVER refused the tool policy: {response['error']}. "
            f"Fix config/profiles.json on the SERVER (explicit allowed_tools list), then restart the CLIENT."
        )

    # 2) Single install path — identical to every other init (lazy re-init, reconnects).
    # provider=None on purpose: the orchestrator's ToolFetcher is only needed for
    # LATER policy re-fetches; step 4 wires the real provider in. NOTE: no working_root
    # injection needed here - tools resolve it per turn from the conversation's DB row.
    orchestrator = RemoteToolOrchestrator(provider=None)
    allowed = response.get("allowed_tools")
    if not isinstance(allowed, list):
        raise RuntimeError(
            "CLIENT cannot start - the SERVER tool policy carries no explicit allowed_tools list."
        )
    count = orchestrator.install_from_response(response)
    if count == 0 and allowed:
        target = _target_display()
        raise RuntimeError(
            f"SERVER at {target} allowed {len(allowed)} tool name(s) but none matches a local "
            f"builtin tool in CLIENT/tools/builtin. Check that the client code is up to date."
        )

    logger.info(f"Remote tools initialized: {count} tool(s) allowed by the SERVER policy")
    return response, orchestrator


def _target_display() -> str:
    """Human-readable SERVER target for error messages."""
    from client_config import get_connection_mode, get_web_relay_address, COOLEMS_CLIENT_SERVER_ADDRESS
    if get_connection_mode() == "web_relay":
        return f"relay {get_web_relay_address() or '<not saved>'}"
    return f"direct {COOLEMS_CLIENT_SERVER_ADDRESS}"


async def init_provider_and_app(provider_name: str, api_url: str):
    """Initialize the AI provider for CLIENT operation.

    CLIENT-SIDE ONLY - supports 'coolems_client' provider exclusively.
    All requests flow through SERVER relay (WebSocket). Direct LLM access is blocked.

    Args:
        provider_name: MUST be "coolems_client"
        api_url: Ignored for coolems_client (uses WebSocket connection)

    Returns:
        Tuple of (provider, tool_orchestrator, agent, model_name, db_path)

    Raises:
        ValueError if any non-coolems_client provider is requested.
        RuntimeError when the SERVER cannot deliver the tool policy, or refuses it.
    """
    # ENFORCE: CLIENT can ONLY use coolems_client provider
    if provider_name != "coolems_client":
        raise ValueError(
            f"CLIENT cannot use provider '{provider_name}'. "
            f"CLIENT must connect to SERVER via 'coolems_client' (WebSocket relay). "
            f"All LLM requests MUST go through the SERVER. "
            f"To start a local UI, run code.py in the SERVER root folder."
        )

    # ── STEP 1+2: fetch the SERVER tool policy and build the local catalog FIRST ──
    # (see module docstring). The provider step below then wires the live provider into
    # the orchestrator for later policy re-fetches.
    try:
        _response, tool_orchestrator = await _fetch_and_install_from_server()
    except ImportError as e:
        raise RuntimeError(
            f"RemoteToolOrchestrator not available ({e}). "
            f"CLIENT cannot operate without its tools layer."
        ) from e
    except Exception as e:
        # Re-raise our own descriptive RuntimeErrors unchanged; wrap anything else.
        if isinstance(e, RuntimeError) and "CLIENT cannot start" in str(e):
            raise
        logger.error(f"Failed to initialize remote tools at startup ({type(e).__name__}: {e})")
        raise RuntimeError(
            f"CLIENT cannot start - SERVER did not deliver the tool policy "
            f"({type(e).__name__}: {e}). "
            f"Start the COOLEMS SERVER first (code.py in the server root folder) and make sure "
            f"its address/port match CLIENT config settings.json, then restart the CLIENT."
        ) from e

    # ── STEP 3: build the real provider ──
    provider = get_provider(provider_name, api_url, PROVIDER_DEFAULT_TIMEOUT)
    ProviderManager.set_provider(provider)

    # (2026-08-26 singleton fix, defensive double-set): keeps the ProviderManager class
    # bound at module import and the one registered in sys.modules agreeing even if the
    # loader ever installs a second copy of app.provider_manager. Tool code imports
    # through sys.modules; set_provider() above must land on the same class it sees,
    # otherwise it would read an EMPTY singleton -> "No active provider configured".
    import sys as _sys_pm
    try:
        _pm_mod = _sys_pm.modules.get("app.provider_manager")
        if _pm_mod is not None and getattr(_pm_mod, "ProviderManager", None) is not ProviderManager:
            _pm_mod.ProviderManager.set_provider(provider)
            logger.info("[INIT] Provider also registered on the sys.modules app.provider_manager class (singleton parity)")
    except Exception as e:
        logger.warning(f"[INIT] Could not mirror provider into the sys.modules ProviderManager ({type(e).__name__}: {e})")

    # ── STEP 4: wire the provider into the orchestrator (ToolFetcher for later use) ──
    tool_orchestrator.provider = provider
    from tools.remote_tools.tool_fetcher import ToolFetcher
    tool_orchestrator._fetcher = ToolFetcher(provider)

    # Log provider info (one line: the rest of this block is the same fact restated)
    lifecycle(logger, "Provider initialized: %s at %s (relay to SERVER; OCR stays remote)",
              provider.name, provider.api_url)

    # Set OCR models (delegated to remote server)
    ProviderManager.set_ocr_models([config.MODEL_NAME])
    try:
        _pm_mod2 = _sys_pm.modules.get("app.provider_manager")
        if _pm_mod2 is not None and getattr(_pm_mod2, "ProviderManager", None) is not ProviderManager:
            _pm_mod2.ProviderManager.set_ocr_models([config.MODEL_NAME])
    except Exception as e:
        logger.warning(f"[INIT] Could not mirror OCR models into the sys.modules ProviderManager ({type(e).__name__}: {e})")

    # ── STEP 5: agent — DNA modules are the CLIENT's own app.dna package ──
    import types as _types
    from app.dna import get_agent
    if isinstance(get_agent, _types.ModuleType):
        # Defensive: 'from app.dna import get_agent' can bind the SUBMODULE (app.dna.get_agent)
        # when the package attribute was shadowed in sys.modules. Unwrap to the function.
        logger.warning("[INIT] app.dna.get_agent resolved to a module - unwrapping submodule")
        get_agent = getattr(get_agent, "get_agent", None)
    if not callable(get_agent):
        raise RuntimeError(
            "app.dna.get_agent is unavailable - cannot initialize the agent. "
            "Check that CLIENT/app/dna is intact."
        )
    try:
        agent = get_agent()
    except Exception as e:
        raise RuntimeError(
            f"Agent initialization failed ({type(e).__name__}: {e}). "
            f"The agent reads CLIENT/app/dna/identity.json - check that file and the [INIT] logs above."
        ) from e

    # Log provider capabilities
    logger.debug("Provider capabilities: name=%s, api_url=%s", provider.name, provider.api_url)

    # ── STEP 6: SERVER status + model choice WITHOUT a second connection ──
    # bootstrap_framework() already authenticated on its own socket and handed us the
    # auth_ok frame (allowed_models / role / context_window). Re-connecting just to ask
    # "are you there, which models?" cost ~2.3 s of boot and returned the same data
    # (measured 2026-12). The live check stays as the fallback for an auth frame that
    # carried no model list (older SERVER), so nothing is silently assumed.
    from app.providers.bootstrap import last_auth as _last_auth
    _auth = _last_auth()
    models = [m for m in (_auth.get("allowed_models") or []) if m]
    if models:
        lifecycle(logger, "SERVER connection OK (%d model(s) available, authenticated during boot)",
                  len(models))
        config.MODEL_NAME = models[0]
        lifecycle(logger, "Using SERVER model: %s", config.MODEL_NAME)
        # Boot already proved reachability: let the UI startup skip its own probe.
        provider.boot_verified = True
    else:
        is_healthy, error_msg, models = await provider.health_check(force=True)
        if is_healthy:
            lifecycle(logger, "SERVER connection OK (%d model(s) available)", len(models))
            if models:
                config.MODEL_NAME = models[0]
                lifecycle(logger, "Using SERVER model: %s", config.MODEL_NAME)
            provider.boot_verified = True
        else:
            logger.error(f"SERVER connection FAILED: {error_msg}")

    return provider, tool_orchestrator, agent, config.MODEL_NAME, DB_PATH


def resolve_provider_and_url(cli_provider: str = None):
    """Resolve the final provider name and API URL for CLIENT operation.

    CLIENT-SIDE - ONLY supports coolems_client. All other providers are BLOCKED.

    Args:
        cli_provider: Optional provider override from command line (MUST be "coolems_client")

    Returns:
        Tuple of (provider_name, api_url) where provider_name is always "coolems_client"

    Raises:
        ValueError if any non-coolems_client provider is requested.
    """

    if cli_provider:
        provider_name = cli_provider.strip().lower()
    else:
        # Default to coolems_client - no other option for CLIENT
        provider_name = "coolems_client"

    if provider_name != "coolems_client":
        raise ValueError(
            f"CLIENT cannot use provider '{provider_name}'. "
            f"It must connect to SERVER via 'coolems_client' (WebSocket relay). "
            f"To start a local UI with direct LLM access, run code.py in the SERVER root folder."
        )

    api_url = ""  # coolems_client uses WebSocket, no API URL needed
    logger.info("Using coolems_client provider (WebSocket connection to SERVER)")

    return provider_name, api_url
