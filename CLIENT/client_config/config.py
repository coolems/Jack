"""COOLEMS CLIENT configuration - all client-side values live here. NO server secrets.

CLIENT ONLY supports the 'coolems_client' provider: every request goes through the
SERVER via WebSocket relay; direct LLM access is BLOCKED in CLIENT code. The server
address comes from the Settings UI -> settings.json (SINGLE SOURCE OF TRUTH). Server
config with secrets lives in root config/config.py, never in the CLIENT distribution.

This module is the public facade: static constants by domain + derived helpers. All
settings-persistence code lives in the ./_settings_io sub-package and is re-exported
here so `from client_config import ...` keeps working unchanged.
"""

import logging
import os
from typing import Optional

# --- Settings persistence / search engines / connection / runtime tab (_settings_io) ---
from ._settings_io import (  # noqa: F401  (re-exported for 'from client_config import ...')
    load_settings as _load_settings,
    save_settings as _save_settings,
    resolve_client_server_address as _resolve_client_server_address,
    get_server_address_list,
    get_good_server,
    remember_good_server as _remember_good_server,
    normalize_server_addresses as _normalize_server_addresses,
    get_local_lan_ip as _get_local_lan_ip,
    DEFAULT_PORT as _COOLEMS_DEFAULT_PORT,
    SEARCH_ENGINES_FILE as _SEARCH_ENGINES_FILE,
    validate_engine_entry as _validate_engine_entry,
    load_search_engines,
    save_search_engines,
    get_runtime_settings,
    is_question_dialog_color,
    coerce_question_dialog_color as _coerce_question_dialog_color,
    coerce_image_gen_size as _coerce_image_gen_size,
    CONSENT_KINDS,
    CONSENT_SETTING_KEYS,
    CONSENT_NEVER_AUTO_KINDS,
    CONSENT_AUTO_APPROVE_DEFAULT,
    CONSENT_AUTO_APPROVE_SECONDS_DEFAULT,
    QUESTION_DIALOG_COLOR_DEFAULT,
    QUESTION_DIALOG_HEX_LEN,
    PYTHON_EXEC_AUTO_APPROVE_DEFAULT,
    PYTHON_EXEC_AUTO_APPROVE_SECONDS_DEFAULT,
    IMAGE_GEN_TIER_DEFAULT,
    IMAGE_GEN_TIERS,
    IMAGE_GEN_WIDTH_DEFAULT,
    IMAGE_GEN_HEIGHT_DEFAULT,
    IMAGE_GEN_SIZE_MIN,
    IMAGE_GEN_SIZE_MAX,
)


# ============================================================
# Context / Token Limits
# CONTEXT_WINDOW_TOKENS is set dynamically from SERVER during the auth handshake -
# no fallback value exists on purpose.
# ============================================================
CONTEXT_WINDOW_TOKENS: int | None = None
HISTORY_CONTEXT_FRACTION: float = 0.90    # Fraction of the context window usable for message history
CHARS_PER_TOKEN: float = 4.0              # Rough chars-per-token factor for budgeting/trimming
SYSTEM_PROMPT_TOKENS_ESTIMATE: int = 2000
IMAGE_TOKENS_PER_512PX: int = 4000

# --- Provider / Model (Client Side) ---
PROVIDER: str = "coolems_client"          # Only this provider is supported on the CLIENT
DEFAULT_ROLE_NO_KEY: str = "user"         # Role used by tool_executor when no API key is set
MODEL_NAME: str = ""                      # Auto-detected from SERVER loaded models at runtime; do not hardcode here

# NOTE: CHROME_CDP_PORT and WEB_SEARCH_* values are NOT defined here - the SERVER ships
# them to CLIENT-side tools via config_constants (server SoT).

# --- Local CLIENT Web UI Port ---
# HTTP port the CLIENT web UI binds to (entry/cli_parser.py --port default). Mirror of
# SERVER config/config.py CLIENT_UI_PORT - change both together.
CLIENT_UI_PORT: int = 8000

# --- Logging Verbosity (mirror of SERVER config/config.py LOG_MODE - change both together) ---
#   "base" -> errors/minimal ONLY | "mid" -> + lifecycle events | "full" -> everything.
#   Env override: COOLEMS_LOG_MODE=base|mid|full. See CLIENT/app/logging_config.py.
LOG_MODE: str = "mid"

# --- Client-local OCR llama-server port ---
# Side port the CLIENT's dedicated local OCR llama-server binds to (127.0.0.1 only).
# Mirror of SERVER config/config.py LLAMA_OCR_SERVER_PORT - parity enforced by
# tools/test_tools/test_shared_copies_identical.py.
OCR_SERVER_PORT: int = 5010

# --- Proxy Header Trust ---
# When True, X-Forwarded-For may override the socket address as the client identity.
# The header is client-controlled, so honour it only behind a reverse proxy you trust.
TRUST_PROXY_HEADERS: bool = False


# Module-level cached primary server address (resolved once at import time; requires
# CLIENT restart after UI changes - this is by design).
COOLEMS_CLIENT_SERVER_ADDRESS: str = _resolve_client_server_address()

# --- Web Relay UI availability switch ---
# WEB_RELAY_UI_ENABLED controls whether the "Internet Web Relay" option is visible in
# the Settings UI at all. False hides the whole Connection Mode group AND forces pure
# Direct mode (get_connection_mode() always returns 'direct'), so a stale saved relay
# configuration can never activate silently. Read at import time; requires restart.
# This code is still under development. Please do not use it yet.
WEB_RELAY_UI_ENABLED: bool = False


def get_connection_mode() -> str:
    """Connection mode for the SERVER link ('relay' | 'direct').

    settings.json is the source of truth ('connection_mode'); env vars override it."""
    if not WEB_RELAY_UI_ENABLED:
        return "direct"  # hard kill switch - relay option disabled by CLIENT config

    env = os.environ.get("COOLEMS_CONNECTION_MODE", "").strip().lower()
    if env in ("direct", "web_relay"):
        return env
    try:
        v = str(_load_settings().get("connection_mode") or "").strip().lower()
    except Exception:
        v = ""
    return v if v in ("direct", "web_relay") else "direct"


def get_web_relay_address() -> Optional[str]:
    """Host and port of the web relay, or None when no host is configured.

    relay_host + relay_port in settings.json are the source of truth;
    COOLEMS_RELAY_HOST/PORT env vars override them."""
    host = os.environ.get("COOLEMS_RELAY_HOST", "").strip() or \
        str(_load_settings().get("relay_host") or "").strip()
    if not host:
        return None
    port_env = os.environ.get("COOLEMS_RELAY_PORT", "").strip()
    if port_env.isdigit():
        port = int(port_env)
    else:
        try:
            port = int(str(_load_settings().get("relay_port") or "").strip())
        except (TypeError, ValueError):
            port = 0
    return f"{host}:{port}" if port and 1 <= port <= 65535 else host


# ============================================================
# Direct WS / Relay protocol constants
# SYNC RULE: the WEB_RELAY_* / WS_HANDSHAKE_TIMEOUT values below MUST stay identical to
# the "Web Relay / Direct WS Connection Constants" section in <repo>/config/config.py
# (SERVER truth) and web_server_relay/index.php - all three ends must agree on heartbeat,
# message size and handshake timeouts.
# PROTOCOL_VERSION MUST match the SERVER's PROTOCOL_VERSION (<repo>/config/config.py).
# Sent in every auth frame, echoed back in auth_ok; a mismatch is rejected with an
# actionable error. Unknown frame types are ignored by this client build.
# ============================================================
PROTOCOL_VERSION: int = 5

COOLEMS_DIRECT_WS_PORT: int = 8080
WEB_RELAY_MAX_MESSAGE_SIZE: int = 1048576 * 10
WEB_RELAY_HEARTBEAT_INTERVAL: int = 30
WEB_RELAY_HEARTBEAT_TIMEOUT: int = 10   # Timeout (s) before a dead peer is dropped (ping_timeout on connect)
WS_HANDSHAKE_TIMEOUT: int = 10          # Timeout (s) for the WS auth handshake
WEB_RELAY_DEFAULT_PORT: int = 8443      # Default relay port when get_web_relay_address() has no explicit port

# --- Model Switch Timing (CLIENT side, single source of truth) ---
# The SERVER never reloads: every node keeps the model it started with, so the
# 'model_switch' frame is answered INSTANTLY with a routing verdict. These bound the
# connect+verdict window and the whole call.
MODEL_SWITCH_PHASE1_TIMEOUT: int = 30   # (s) WS connect + auth + send command + await the routing verdict
MODEL_SWITCH_CLIENT_BUDGET_SEC: int = 60  # (s) hard ceiling for the whole switch call (bounds a hung SERVER)

# --- Backend-outage resilience ---
# When the SERVER tags a chat error as 'backend_unavailable' (HTTP 503, OOM reserve,
# no-progress watchdog, expert reload), the CLIENT preserves the in-flight call and
# resumes it instead of failing the turn. These bound that wait and the escape hatch.
BACKEND_RESUME_POLL_SEC: float = 5.0       # (s) between health polls while the backend reloads
BACKEND_RESUME_MAX_WAIT_SEC: float = 600.0 # (s) total wait budget before giving up (covers Strata's ~92 GB expert reload)
BACKEND_OFFER_SWITCH_AFTER_SEC: float = 45.0  # (s) down before the switch-model question card is offered
BACKEND_STATUS_POLL_SEC: float = 5.0       # (s) self-poll cadence for the dialog's live status (fallback when no fleet_status push)
BACKEND_PROBE_TIMEOUT_SEC: float = 5.0     # (s) ceiling for ONE reachability/catalog probe so a hung SERVER never blocks past the poll interval

# --- Bootstrap wait (CLIENT startup -> SERVER delivery) ---
# The CLIENT often starts while the SERVER is still booting / loading its model, so
# bootstrap_framework() waits patiently instead of crashing on a refused connection.
# Bounded by BOOTSTRAP_MAX_WAIT_SEC (env override: COOLEMS_CLIENT_BOOTSTRAP_MAX_WAIT);
# after the budget is exhausted startup fails with ONE clean, actionable message.
BOOTSTRAP_MAX_WAIT_SEC: int = 1800          # total wait budget for SERVER delivery at startup (30 min)
BOOTSTRAP_RETRY_INITIAL_DELAY: float = 2.0  # first retry delay after a failed attempt (s)
BOOTSTRAP_RETRY_MAX_DELAY: float = 5.0      # backoff cap between retries (s) - low cap = less dead time mid-backoff
BOOTSTRAP_PROGRESS_LOG_SEC: int = 30        # seconds between "waiting for SERVER" progress logs
BOOTSTRAP_ATTEMPT_TIMEOUT: float = 60.0     # per-attempt ceiling so a hung handshake never blocks the wait loop

# ============================================================
# TLS / SSL Certificate Verification Settings
# ============================================================
# Direct mode: when True, CLIENT verifies the SERVER's TLS certificate using
# COOLEMS_SERVER_CERT_PATH (copy SERVER cert to CLIENT/certs/server_ca.crt). Default
# False for backward compatibility with self-signed certs on LAN.
# Relay mode runs on a PUBLIC host: the transport FAILS CLOSED unless either full CA
# verification (WEB_RELAY_VERIFY_SSL_CERTS=True) or a usable cert pin below is
# configured - there is no silent CERT_NONE fallback for relay connections.
WEB_RELAY_VERIFY_SSL_CERTS: bool = False

# Certificate PINNING for the client->relay link. Same contract as the SERVER-side
# WEB_RELAY_CERT_PIN_FINGERPRINT: empty = legacy behavior; set a "sha256/<base64-of-DER>"
# pin (or path to the relay .pem/.crt) and every other certificate is rejected at
# handshake time, before any API key crosses the wire.
WEB_RELAY_CERT_PIN_FINGERPRINT: str = ""

COOLEMS_DIRECT_VERIFY_SSL_CERTS: bool = False

# Path to the SERVER's CA certificate file for direct-mode TLS verification.
COOLEMS_SERVER_CERT_PATH: str = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "certs", "server_ca.crt"
)

# --- Multi-Chat Background Sessions ---
# A chat's AI session keeps running in the CLIENT backend even while you view another chat.
CHAT_BACKGROUND_FRAME_BUFFER: int = 400   # frames kept per background chat until it finishes (bounded memory)
# The UI LRU cap on simultaneously open per-chat sockets lives in static/ui/chat-socket-pool.js
# (ChatSocketPool.maxOpen) - that JS file is the single source of truth; deliberately NO mirror here.

# --- Live steering ---
# While an agentic task is running, typed prompt-box text is queued on the chat's channel
# and injected into the ReAct loop at its next safe step. Bounded; oldest entries dropped first.
CHAT_STEER_QUEUE_MAX: int = 32

# --- ask_user_question ---
# 'blocking' waits with no time limit (the session clock pauses); 'timed' waits at most
# QUESTION_TIMEOUT_DEFAULT_SEC, then closes the card and returns TIMEOUT (not a refusal).
QUESTION_TIMEOUT_DEFAULT_SEC: int = 120
#: Candidates the card may show. More than this cannot be read in one glance.
QUESTION_MAX_OPTIONS: int = 6

# --- MCP servers ---
# Servers are declared in CLIENT/client_config/mcp_servers.json and DISABLED by default:
# enabling one is a human edit, and its first tool call still asks a consent card ('subprocess'
# for stdio, 'url' for http; http additionally passes the SSRF gate). These constants bound
# what reaches the context window, not whether a server is allowed.
MCP_TEXT_PREVIEW_CHARS: int = 4000      # payload preview handed to the model (rest spills)
MCP_INSTRUCTIONS_MAX_CHARS: int = 1200  # server instructions as untrusted data in the prompt
MCP_TIMEOUT_DEFAULT_SEC: int = 30       # per-request wall clock when an entry sets none
MCP_TIMEOUT_MAX_SEC: int = 300          # clamp for an entry's timeout_sec
MCP_SPILL_KEEP_FILES: int = 20          # .temp/mcp/* payloads kept for full results

# --- Provider Defaults ---
PROVIDER_DEFAULT_TIMEOUT: int = 9300    # HTTP/WS timeout (s) for provider API calls (single source of truth)
PROVIDER_DEFAULT_TEMPERATURE: float = 0.6  # Generation temperature default (mirrors SERVER LLAMA_SERVER_TEMP)

# --- Agentic Loop ---
AGENTIC_MAX_TOOL_ITERATIONS: int = 2000             # Max total tool iterations (prevents infinite loops)
#: Max consecutive marker-free prose replies before the loop asks for a final answer.
#: ONE prose turn between two tool batches must not end productive runs mid-task;
#: 2 keeps a genuine stall bounded without cutting real work short.
AGENTIC_MAX_THINKING_ITERATIONS: int = 2
AGENTIC_TOKEN_WARNING_THRESHOLD: float = 0.95     # Fraction of the MESSAGE-LIST budget where the trimming warning fires
#: Fraction of the FULL context window (CONTEXT_WINDOW_TOKENS, what the UI status bar shows)
#: at which the context-guardian [SYSTEM NOTICE] is injected - guardian and UI can never disagree.
AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION: float = 0.90
AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS: int = 3  # Bounded so a pathological prompt cannot loop forever
AGENTIC_TOOL_OUTPUT_MAX_CHARS: int = 6000         # UI frame budget for the `tool_end` notification only (ReAct history keeps the real result)
#: Pre-flight budget: reject a single tool call whose serialized arguments exceed this many
#: characters BEFORE execution, with a notice asking the model to split (~12K chars ~ 3K tokens).
AGENTIC_MAX_TOOL_ARGS_CHARS: int = 12000
#: On a truncated generation (finish_reason == "length") resume the model with thinking
#: DISABLED so the continuation is emitted concisely instead of re-burning the output budget.
AGENTIC_TRUNCATION_RESUME_THINKING: bool = False

# --- Database ---
# Anchored to the CLIENT start point (<CLIENT>/) instead of CWD-relative, so a process
# started from another folder cannot create stray chat_history.db files outside the tree.
_DB_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH: str = os.path.join(_DB_DIR, "chat_history.db")

# --- File Handling ---
FILE_MAX_SIZE_BYTES: int = 2147483648
FILE_MAX_TEXT_CONTENT_BYTES: int = 5242880
FILE_MAX_WRITE_BYTES: int = 3221225472
FILE_EXEC_OUTPUT_TRUNCATE_CHARS: int = 10000
FILE_EXEC_ERROR_TRUNCATE_CHARS: int = 2000
FILE_EXEC_TIMEOUT: int = 300

# --- Image Generation / Self-Unpacking Tools ---
# Single source of truth is SERVER config/config.py; these local values keep CLIENT disk
# code (tool_executor, bootstrap) importable before any tools_response arrives. The SERVER
# ships the same names in tools_response 'config_constants' for delivered tool sources.
IMAGE_SUBPROCESS_TIMEOUT: int = 300                     # Max wait (s) for image gen subprocess
IMAGE_SUBPROCESS_TIMEOUT_OFFLOAD: int = 1800            # Max wait (s) for GPU-offloaded tiers (CPU offload + first-run multi-GB download safety net)
TOOLS_BOOTSTRAP_TIMEOUT_SEC: int = 10800                # Max wait (s) for a self-unpacking tool's first-run setup (venv + pip install + large model download; 3h safety net)


# ============================================================
# Derived Helpers
# ============================================================

def get_api_url() -> str:
    """Return the API URL for the configured provider.

    Always empty for 'coolems_client' (the CLIENT talks to the SERVER over WebSocket);
    any other provider raises ValueError."""
    if PROVIDER == "coolems_client":
        return ""  # Client connects via WebSocket, no local API URL needed
    raise ValueError(f"CLIENT cannot use provider '{PROVIDER}'. Only 'coolems_client' is supported.")


def get_provider_name() -> str:
    """Return the configured provider name (always 'coolems_client' in CLIENT)."""
    return PROVIDER


def max_history_tokens() -> int:
    """Max history tokens from the SERVER-provided context window.

    Raises RuntimeError when CONTEXT_WINDOW_TOKENS has not arrived yet - no hardcoded value."""
    if CONTEXT_WINDOW_TOKENS is None:
        raise RuntimeError(
            "CONTEXT_WINDOW_TOKENS not set - SERVER handshake not completed. "
            "This should never happen in normal operation as context_window "
            "is received from SERVER during auth_ok."
        )
    return int(CONTEXT_WINDOW_TOKENS * HISTORY_CONTEXT_FRACTION)


def estimate_tokens(text: str) -> int:
    """Rough token estimate using CHARS_PER_TOKEN - budgeting/trimming only.

    Never returns 0 (empty text counts as 1 token)."""
    if not text:
        return 1
    return max(1, round(len(text) / CHARS_PER_TOKEN))


def get_context_window() -> int:
    """Live read of CONTEXT_WINDOW_TOKENS (SERVER may rewrite it after every auth)."""
    return CONTEXT_WINDOW_TOKENS


def set_context_window(window, source: str = "") -> int | None:
    """Adopt *window* as the live CONTEXT_WINDOW_TOKENS; return the value now in force.

    Called on every stats frame with the serving backend's own window (TokenStats.context_window),
    so the trim budget, the context guardian and the status bar stay on ONE number.
    Missing/zero/unchanged values are a no-op."""
    global CONTEXT_WINDOW_TOKENS
    try:
        value = int(window or 0)
    except (TypeError, ValueError):
        return CONTEXT_WINDOW_TOKENS
    if value <= 0 or value == CONTEXT_WINDOW_TOKENS:
        return CONTEXT_WINDOW_TOKENS
    previous = CONTEXT_WINDOW_TOKENS
    CONTEXT_WINDOW_TOKENS = value
    logging.getLogger("COOLEMS").info(
        f"[CLIENT] context_window {previous} -> {value} (source: {source or 'unknown'})"
    )
    return CONTEXT_WINDOW_TOKENS


def get_model_name() -> str:
    """Live read of MODEL_NAME (boot-time default until SERVER reports the loaded model)."""
    return MODEL_NAME