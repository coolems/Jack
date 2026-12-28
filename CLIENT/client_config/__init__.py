"""COOLEMS Client Configuration Package.

Client-only config - NO server secrets. For server config with secrets see root
config/config.py. Import everything from here:
    from client_config import MODEL_NAME, PROVIDER_DEFAULT_TIMEOUT, get_api_url"""

from .config import (
    # --- Context / Token Limits ---
    CONTEXT_WINDOW_TOKENS,
    HISTORY_CONTEXT_FRACTION,
    CHARS_PER_TOKEN,
    SYSTEM_PROMPT_TOKENS_ESTIMATE,
    IMAGE_TOKENS_PER_512PX,

    # --- Provider / Model (Client Side) ---
    PROVIDER,

    # --- Logging Verbosity (mirror of SERVER config/config.py LOG_MODE - change both together) ---
    LOG_MODE,           # (2026-12 logging rework) "min" | "med" | "full" verbosity switch

    # --- Default Role ---
    DEFAULT_ROLE_NO_KEY,

    # --- Local CLIENT Web UI Port (default for entry/cli_parser.py --port;
    # mirror of SERVER config/config.py CLIENT_UI_PORT - change both together) ---
    CLIENT_UI_PORT,

    # --- Client-local OCR llama-server port (mirror of SERVER
    # config/config.py LLAMA_OCR_SERVER_PORT - change both together) ---
    OCR_SERVER_PORT,

    # --- Proxy Header Trust ---
    TRUST_PROXY_HEADERS,

    # --- Coolems Client Connection Settings ---
    COOLEMS_CLIENT_SERVER_ADDRESS,
    USE_WEB_SERVER,
    get_connection_mode,        # 'web_relay' | 'direct' from settings.json 'use_relay' (default direct)
    get_web_relay_address,      # relay host[:port] from settings.json (or None)
    get_relay_verify_ssl_certs,     # relay TLS CA verification flag from settings.json
    get_relay_cert_pin_fingerprint, # relay cert pin from settings.json
    get_direct_cert_pin_fingerprint,  # (H1) direct-mode cert pin from settings.json
    WEB_RELAY_HEARTBEAT_INTERVAL,
    WEB_RELAY_HEARTBEAT_TIMEOUT,
    WS_HANDSHAKE_TIMEOUT,
    CLIENT_VERSION_CHECK_TIMEOUT,
    WEB_RELAY_MAX_MESSAGE_SIZE,
    COOLEMS_DIRECT_VERIFY_SSL_CERTS,
    COOLEMS_SERVER_CERT_PATH,
    COOLEMS_RECONNECT_MIN_DELAY,
    COOLEMS_RECONNECT_MAX_DELAY,
    COOLEMS_DIRECT_WS_PORT,
    WEB_RELAY_DEFAULT_PORT,

    CHAT_BACKGROUND_FRAME_BUFFER,   # (2026-09-08 multi-chat) background frame buffer per chat
    CHAT_STEER_QUEUE_MAX,           # (2026-10-23 live steering) max queued mid-run user messages

    # --- ask_user_question ---
    QUESTION_TIMEOUT_DEFAULT_SEC,
    QUESTION_MAX_OPTIONS,
    # Question-card tint: default + the strict '#rrggbb' check the settings
    # endpoint uses, so the UI, the endpoint and the live reader share ONE rule.
    QUESTION_DIALOG_COLOR_DEFAULT,
    is_question_dialog_color,

    # --- MCP servers ---
    # Servers themselves are declared in CLIENT/client_config/mcp_servers.json and stay disabled
    # until the human enables them; these bound what a server's payload may reach.
    MCP_TEXT_PREVIEW_CHARS,
    MCP_INSTRUCTIONS_MAX_CHARS,
    MCP_TIMEOUT_DEFAULT_SEC,
    MCP_TIMEOUT_MAX_SEC,
    MCP_SPILL_KEEP_FILES,

    MODEL_NAME,

    # --- Model Switch Timing (CLIENT side) ---
    MODEL_SWITCH_PHASE1_TIMEOUT,
    MODEL_SWITCH_PROGRESS_LOG_SEC,
    MODEL_SWITCH_CLIENT_BUDGET_SEC,

    # --- Backend-outage resilience (2026-11-19 Strata OOM / engine restart) ---
    BACKEND_RESUME_POLL_SEC,
    BACKEND_RESUME_MAX_WAIT_SEC,
    BACKEND_OFFER_SWITCH_AFTER_SEC,
    BACKEND_STATUS_POLL_SEC,
    BACKEND_PROBE_TIMEOUT_SEC,

    # --- Bootstrap wait (CLIENT startup -> SERVER delivery) ---
    BOOTSTRAP_MAX_WAIT_SEC,
    BOOTSTRAP_RETRY_INITIAL_DELAY,
    BOOTSTRAP_RETRY_MAX_DELAY,
    BOOTSTRAP_PROGRESS_LOG_SEC,
    BOOTSTRAP_ATTEMPT_TIMEOUT,
    # --- Provider Defaults ---
    PROVIDER_DEFAULT_TIMEOUT,
    PROVIDER_DEFAULT_TEMPERATURE,
    PROVIDER_STREAM_WAIT_TIMEOUT_SEC,
    PROVIDER_STREAM_IDLE_TIMEOUT_SEC,

    # --- Agentic Loop ---
    AGENTIC_MAX_TOOL_ITERATIONS,
    AGENTIC_TOKEN_WARNING_THRESHOLD,
    AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION,
    AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS,
    AGENTIC_REPEAT_CALL_WINDOW,
    AGENTIC_MAX_CONSECUTIVE_SAME_TOOL,
    AGENTIC_TOOL_OUTPUT_MAX_CHARS,
    AGENTIC_TOOL_RESULT_MAX_CHARS,
    AGENTIC_TOOL_RESULT_TAIL_CHARS,
    AGENTIC_TOOL_RESULT_SPILL_KEEP,
    AGENTIC_MAX_TOOL_ARGS_CHARS,
    AGENTIC_TRUNCATION_RESUME_THINKING,
    AGENTIC_NOTICE_TTL_ITERATIONS,

    # --- Database ---
    DB_PATH,


    # --- File Handling ---
    FILE_MAX_SIZE_BYTES,
    FILE_MAX_TEXT_CONTENT_BYTES,
    FILE_MAX_WRITE_BYTES,
    FILE_EXEC_OUTPUT_TRUNCATE_CHARS,
    FILE_EXEC_ERROR_TRUNCATE_CHARS,
    FILE_EXEC_TIMEOUT,
    FILE_EXEC_MAX_TIMEOUT,
    PYEXEC_ABORT_RESULT_PREFIX,

    # --- Derived Helpers ---
    get_api_url,
    get_provider_name,
    max_history_tokens,
    estimate_tokens,
    # (2026-08-20) live readers -- prefer these over bare name imports for values the
    # SERVER updates at runtime (context window, model).
    get_context_window,
    set_context_window,   # adopt the SERVING model's window from a stats frame
    context_window_scope,        # (2026-12-15 M7) per-turn/sub-agent window override
    reset_context_window_scope,
    get_model_name,
    _load_settings,
    _save_settings,
    _resolve_client_server_address,
    get_server_address_list,
    # (2026-09-01 sticky failover) known-good server memory
    get_good_server,
    _remember_good_server,
    # (2026-10-02) Runtime tab - python_exec dialog behavior (live reader)
    get_runtime_settings,
    # (2026-11-07) consent card kinds + their settings.json key pairs. Exported so the
    # settings endpoints and the UI stay driven by ONE list (CONSENT_KINDS) instead of
    # per-file hardcoded copies. 'desktop' = Computer Use (tools/computer_use/*).
    CONSENT_KINDS,
    CONSENT_SETTING_KEYS,
)

# --- CLIENT version stamp (read-only; see client_version.py) ---
from . import client_version  # noqa: F401  (re-exported: 'from client_config import client_version')

# --- Search engines (search_engines.json - single source of truth) ---
from .config import (  # noqa: F401,E501  (re-exported for 'from client_config import ...')
    load_search_engines,
    save_search_engines,
)
