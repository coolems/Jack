"""Server provider initialization module.

SERVER ONLY — Supports 'llama' as local backend via coolems_server.
Handles initialization for:
  - coolems_server  : Headless WebSocket brain relay (uses SERVER_BACKEND)
  - llama           : Direct llama.cpp backend (legacy mode)
  - strata          : Direct Strata endpoint (SERVER_BACKEND = "strata" picks the
                      same engine when the relay wrapper is used, which is the normal mode)
"""

import os
import glob
import logging

from config import PROVIDER_DEFAULT_TIMEOUT, PROVIDER as CONFIG_PROVIDER, PROFILES_FILE
import config
from app.providers import get_provider
from app.provider_manager import ProviderManager
from app.logging_config import is_verbose, lifecycle

logger = logging.getLogger("COOLEMS.Initialization")


def _resolve_ocr_models_from_profiles() -> list:
    """Resolve OCR model filenames from profile ocr_model paths.

    Reads profiles.json and for each profile with an 'ocr_model' directory,
    finds the actual .gguf model file (excluding mmproj files). Returns a
    deduplicated list of model basenames to use for OCR transcription.
    """
    if not os.path.exists(PROFILES_FILE):
        logger.warning(f"Profiles file not found at {PROFILES_FILE}")
        return []

    try:
        import json
        with open(PROFILES_FILE, "r", encoding="utf-8") as f:
            profiles = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.error(f"Failed to load profiles.json: {e}")
        return []

    ocr_model_names = []
    seen_dirs = set()

    for role_name, profile in profiles.items():
        if not isinstance(profile, dict):
            continue

        ocr_dir = profile.get("ocr_model")
        if not ocr_dir or not isinstance(ocr_dir, str):
            continue

        # Deduplicate by directory to avoid scanning same folder twice
        abs_dir = os.path.abspath(ocr_dir)
        if abs_dir in seen_dirs:
            continue
        seen_dirs.add(abs_dir)

        if not os.path.isdir(abs_dir):
            logger.warning(f"OCR model directory not found for role '{role_name}': {abs_dir}")
            continue

        # Find .gguf files excluding mmproj/projector files
        gguf_files = glob.glob(os.path.join(abs_dir, "*.gguf"))
        for fpath in gguf_files:
            fname_lower = os.path.basename(fpath).lower()
            if "mmproj" in fname_lower or "projector" in fname_lower:
                continue
            basename = os.path.basename(fpath)
            if basename not in ocr_model_names:
                ocr_model_names.append(basename)

    return ocr_model_names


async def init_provider_and_app(provider_name: str, api_url: str):
    """Boot the provider, agent DNA and app wiring in one pass.

    Async: the boot sequence runs inside ONE top-level asyncio.run(_boot()) in code.py.
    Args:
        provider_name: resolved provider ('coolems_server' / 'coolems_client').
        api_url: backend URL for the provider.
        agent: existing Agent instance, or None to build one.
    Returns:
        (provider, agent) ready for the server.
    Note: for coolems_server headless mode, tool_orchestrator and agent are None.
    """

    from app.providers.llama.model_persistence import get_loaded_model_name as _get_last_model_name
    # 2026-08-23: persisted last-loaded model name (source of truth in config/.last_model_loaded.json)
    # Create provider
    provider = get_provider(provider_name, api_url, PROVIDER_DEFAULT_TIMEOUT)

    ProviderManager.set_provider(provider)

    lifecycle(logger, "Provider initialized: %s (api_url=%s) - starting backend server(s)...",
              provider.name, provider.api_url)

    # AUTO-START the local LLM server
    start_result = await provider.start_server()
    if start_result:
        lifecycle(logger, "Provider server ready.")
    else:
        logger.warning("Provider startup had issues - may still work if already running.")

    # Set OCR models from profiles.json ocr_model paths
    if provider_name in ("llama", "coolems_server") and config.SERVER_BACKEND in ("strata", "deepseek", "openai"):
        # 2026-11: OCR needs a dedicated llama.cpp OCR instance (profiles.json 'ocr_model'
        # dirs + ocr_server_manager). Strata serves one chat model and DeepSeek/OpenAI run no OCR
        # instance, so an empty list means OCR requests get a clear refusal instead of a
        # doomed launch. "dynamic" deliberately falls through to the local llama OCR path
        # below (the local llama engine is still available for OCR alongside the fleet).
        ProviderManager.set_ocr_models([])
        logger.info(f"[SERVER] OCR models skipped: the {config.SERVER_BACKEND} backend runs no "
                    f"dedicated OCR instance (config.SERVER_BACKEND = \"{config.SERVER_BACKEND}\"); "
                    f"switch to \"llama\" for OCR")
    elif provider_name in ("llama", "coolems_server"):
        ocr_models = _resolve_ocr_models_from_profiles()
        if ocr_models:
            ProviderManager.set_ocr_models(ocr_models)
            logger.info(f"OCR models resolved from profiles: {ocr_models}")
        else:
            # 2026-08-23: config.MODEL_NAME no longer exists (source of truth is now
            # .last_model_loaded.json). Fall back to the persisted last-loaded model,
            # or an empty list if nothing has ever been loaded.
            _fallback_ocr = _get_last_model_name()
            if _fallback_ocr:
                ProviderManager.set_ocr_models([_fallback_ocr])
                logger.warning("No OCR models found in profiles, falling back to last loaded model: %s", _fallback_ocr)
            else:
                ProviderManager.set_ocr_models([])
                logger.warning("No OCR models found in profiles and no last-loaded model recorded yet")

    # For coolems_server headless mode: no tool orchestrator or agent needed
    if provider_name == "coolems_server":
        tool_orchestrator = None  # Not used in headless server mode
        agent = None
        logger.debug("ToolOrchestrator and Agent skipped (headless server mode)")
    else:
        # For llama mode with UI - these would be needed if tools/logic were present
        tool_orchestrator = None  # Tools are in CLIENT/ folder now
        agent = None

    # Test provider health
    # (2026-12 boot speed) The dynamic fleet is discovered AFTER the port is bound, so a
    # "no backend healthy" answer here is the NORMAL state of a fast boot, not a failure.
    if getattr(provider, "_fleet_discovery_pending", False):
        lifecycle(logger, "[SERVER] Backend fleet discovery deferred until the port is bound "
                          "(boot keeps the relay's time-to-listening under a second)")
        return provider, None, None, _get_last_model_name()

    is_healthy, error_msg, models = await provider.health_check(force=True)
    if is_healthy:
        if provider_name == "coolems_server":
            backend = config.SERVER_BACKEND
            # The count is the operator signal; the full id list is debugging detail (the
            # fleet table already lists what each node serves).
            lifecycle(logger, "[SERVER] Available %s models on startup: %d%s",
                      backend, len(models),
                      f" {models}" if is_verbose() else "")
        else:
            lifecycle(logger, "Provider health check PASSED with %d model(s)", len(models))
            # 2026-08-23: report which persisted model (source of truth) is available.
            _last_model = _get_last_model_name()
            if models and _last_model:
                logger.info(f"Last loaded model '{_last_model}' is available")
            elif models:
                _missing = _last_model if _last_model else "(none recorded)"
                logger.warning(f"Last loaded model '{_missing}' not found in available models: {models}")
    else:
        logger.warning(f"Provider health check FAILED: {error_msg}")

    return provider, tool_orchestrator, agent, _get_last_model_name()


def resolve_provider_and_url(cli_provider: str = None):
    """Resolve the final provider name and API URL for server operation.

    SERVER ONLY — Supports 'llama' (direct), or 'coolems_server' (relay).
    When coolems_server is used, config.SERVER_BACKEND determines the local LLM engine.

    Priority order:
      1. CLI argument (provider=...)
      2. Environment variable PROVIDER
      3. config.py PROVIDER setting

    Args:
        cli_provider: Optional provider override from command line ('llama' or 'coolems_server')

    Returns:
        Tuple of (provider_name, api_url)
    """
    if cli_provider:
        provider_name = cli_provider.strip().lower()
    else:
        provider_name = os.environ.get("PROVIDER", CONFIG_PROVIDER).lower().strip()

    if provider_name == "llama":
        api_url = os.environ.get("LLAMA_URL", config.LLAMA_URL)
        logger.info(f"Using llama.cpp provider at {api_url}")
    elif provider_name == "strata":
        api_url = os.environ.get("STRATA_URL", config.STRATA_URL)
        logger.info(f"Using Strata provider at {api_url}")
    elif provider_name == "deepseek":
        api_url = os.environ.get("DEEPSEEK_URL", config.DEEPSEEK_BASE_URL)
        logger.info(f"Using DeepSeek provider at {api_url}")
    elif provider_name == "openai":
        api_url = os.environ.get("OPENAI_URL", config.OPENAI_BASE_URL)
        logger.info(f"Using OpenAI provider at {api_url}")
    elif provider_name == "coolems_server":
        backend = config.SERVER_BACKEND
        if backend == "llama":
            api_url = os.environ.get("LLAMA_URL", config.LLAMA_URL)
            logger.info(f"Using coolems_server provider with local llama.cpp at {api_url}")
        elif backend == "strata":
            # 2026-11: the brain relays to Strata's own endpoint; it never spawns Strata.
            api_url = os.environ.get("STRATA_URL", config.STRATA_URL)
            logger.info(f"Using coolems_server provider with local Strata at {api_url} "
                        f"(attach-only; key from config/strata_servers.json or config.STRATA_API_KEY)")
        elif backend == "deepseek":
            # 2026-11: the brain relays to DeepSeek's hosted API; attach-only, Bearer key.
            api_url = os.environ.get("DEEPSEEK_URL", config.DEEPSEEK_BASE_URL)
            logger.info(f"Using coolems_server provider with DeepSeek at {api_url} "
                        f"(attach-only; key from config/deepseek_servers.json or config.DEEPSEEK_API_KEY)")
        elif backend == "openai":
            # 2026-11: the brain relays to OpenAI's hosted API; attach-only, Bearer key.
            api_url = os.environ.get("OPENAI_URL", config.OPENAI_BASE_URL)
            logger.info(f"Using coolems_server provider with OpenAI at {api_url} "
                        f"(attach-only; key from config/openai_servers.json or config.OPENAI_API_KEY)")
        elif backend == "dynamic":
            # 2026-11: mixed fleet - llama + strata + deepseek + openai endpoints enumerated together.
            # LLAMA_URL is only the disk-scan/OCR primary; routing uses the registry.
            api_url = os.environ.get("LLAMA_URL", config.LLAMA_URL)
            logger.info(f"Using coolems_server provider with the DYNAMIC fleet (llama + strata "
                        f"+ deepseek + openai); local primary at {api_url}")
        else:
            # Default to llama if SERVER_BACKEND is misconfigured
            api_url = os.environ.get("LLAMA_URL", config.LLAMA_URL)
            logger.warning(
                f"Unknown SERVER_BACKEND '{backend}', defaulting to llama.cpp at {api_url}"
            )
    else:
        raise ValueError(
            f"Unknown server provider: '{provider_name}'. "
            f"Valid server providers: 'llama', 'strata', 'deepseek', 'openai', 'coolems_server'. "
            f"For client providers, use the CLIENT/ folder."
        )

    logger.debug("Resolved provider: %s, API URL: %s", provider_name, api_url)
    return provider_name, api_url
