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
    DEFAULT_ROLE_NO_KEY,

    # --- Logging Verbosity ("base" | "mid" | "full") ---
    LOG_MODE,

    # --- Local CLIENT Web UI Port (default for entry/cli_parser.py --port) ---
    CLIENT_UI_PORT,

    # --- Client-local OCR llama-server port ---
    OCR_SERVER_PORT,

    # --- Proxy Header Trust ---
    TRUST_PROXY_HEADERS,

    # --- Coolems Client Connection Settings ---
    COOLEMS_CLIENT_SERVER_ADDRESS,
    get_connection_mode,        # 'direct' | 'web_relay' from settings.json (default direct)
    WEB_RELAY_UI_ENABLED,       # show/hide the Internet Web Relay option in UI + force direct when off
    get_web_relay_address,      # relay host[:port] from settings.json (or None)
    WEB_RELAY_HEARTBEAT_INTERVAL,
    WEB_RELAY_HEARTBEAT_TIMEOUT,
    WS_HANDSHAKE_TIMEOUT,
    WEB_RELAY_MAX_MESSAGE_SIZE,
    WEB_RELAY_VERIFY_SSL_CERTS,
    WEB_RELAY_CERT_PIN_FINGERPRINT,   # optional cert pin for the relay link
    COOLEMS_DIRECT_VERIFY_SSL_CERTS,
    COOLEMS_SERVER_CERT_PATH,
    COOLEMS_DIRECT_WS_PORT,
    WEB_RELAY_DEFAULT_PORT,

    # --- Protocol Versioning ---
    PROTOCOL_VERSION,
    CHAT_BACKGROUND_FRAME_BUFFER,   # background frame buffer per chat
    CHAT_STEER_QUEUE_MAX,           # max queued mid-run user messages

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
    MODEL_SWITCH_CLIENT_BUDGET_SEC,

    # --- Backend-outage resilience ---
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

    # --- Agentic Loop ---
    AGENTIC_MAX_TOOL_ITERATIONS,
    AGENTIC_MAX_THINKING_ITERATIONS,
    AGENTIC_TOKEN_WARNING_THRESHOLD,
    AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION,
    AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS,
    AGENTIC_TOOL_OUTPUT_MAX_CHARS,
    AGENTIC_MAX_TOOL_ARGS_CHARS,
    AGENTIC_TRUNCATION_RESUME_THINKING,

    # --- Database ---
    DB_PATH,

    # --- File Handling ---
    FILE_MAX_SIZE_BYTES,
    FILE_MAX_TEXT_CONTENT_BYTES,
    FILE_MAX_WRITE_BYTES,
    FILE_EXEC_OUTPUT_TRUNCATE_CHARS,
    FILE_EXEC_ERROR_TRUNCATE_CHARS,
    FILE_EXEC_TIMEOUT,

    # --- Derived Helpers ---
    get_api_url,
    get_provider_name,
    max_history_tokens,
    estimate_tokens,
    # Live readers -- prefer these over bare name imports for values the
    # SERVER updates at runtime (context window, model).
    get_context_window,
    set_context_window,   # adopt the SERVING model's window from a stats frame
    get_model_name,
    _load_settings,
    _save_settings,
    _resolve_client_server_address,
    get_server_address_list,
    # Known-good server memory (sticky failover)
    get_good_server,
    _remember_good_server,
    # Runtime tab - consent dialog behavior + image gen defaults (live reader)
    get_runtime_settings,
    # Consent card kinds + their settings.json key pairs. Exported so the
    # settings endpoints and the UI stay driven by ONE list (CONSENT_KINDS) instead of
    # per-file hardcoded copies. 'desktop' = Computer Use (tools/computer_use/*).
    CONSENT_KINDS,
    CONSENT_SETTING_KEYS,
)

# --- Search engines (search_engines.json - single source of truth) ---
from .config import (  # noqa: F401,E501  (re-exported for 'from client_config import ...')
    load_search_engines,
    save_search_engines,
)