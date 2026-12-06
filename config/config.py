"""COOLEMS SERVER configuration - single source of truth for server-side values.

Values are set here directly (no env-var overrides). WEB_RELAY_* constants are mirrored in
web_server_relay/index.php (standalone PHP deploy that cannot import this package) - keep
them identical. Values consumed by CLIENT-side tools must be listed in
app/providers/coolems/tool_scanner/config_constants.NEEDED_CONSTANTS so the SERVER value
reaches the client. Backend-instance loaders live in config/_instances/ and are re-exported
at the bottom of this module (`from config import ...` keeps working unchanged).
"""

from typing import Optional

# --- Context / Token Limits ---
CONTEXT_WINDOW_TOKENS: int = 185000   # Fallback model context budget. MUST equal the --ctx-size the deployed llama-server runs with. Per-backend ctx/slot from *_servers.json or /props wins; this is what a backend WITHOUT reported ctx sees.
LLAMA_MODEL_DIRS: list = []           # Extra absolute directories scanned for .gguf models (llama_server/models is always scanned too)

# --- Provider / Model ---
PROVIDER: str = "coolems_server"      # Relay mode for server
SERVER_BACKEND: str = "dynamic"       # Local LLM engine: "llama" | "strata" | "deepseek" | "openai" | "dynamic" (all endpoints merged into one fleet)

# --- Logging Verbosity ("base" errors only | "mid" + lifecycle events | "full" everything) ---
# Override per-run without editing code: env COOLEMS_LOG_MODE=base|mid|full or CLI log=<mode>.
LOG_MODE: str = "mid"

# --- Coolems Distributed Provider Configuration ---
COOLEMS_SERVER_HOST: str = "0.0.0.0"  # Host for coolems_server listener (0.0.0.0 = all interfaces)

# --- Web Relay / Direct WS Connection Constants (shared with CLIENT + relay index.php) ---
# PROTOCOL_VERSION rides every auth frame and is echoed in auth_ok; both ends MUST agree (the
# WS handshake closes the socket on mismatch). Bump when message types or field semantics change.
PROTOCOL_VERSION: int = 5
USE_WEB_SERVER: Optional[str] = None              # Web relay address "host:port" (None = direct WS mode on LAN)
WEB_RELAY_MAX_MESSAGE_SIZE: int = 1048576 * 10    # Max WebSocket message size (bytes)
WEB_RELAY_HEARTBEAT_INTERVAL: int = 30            # Keep-alive ping interval (s)
WEB_RELAY_HEARTBEAT_TIMEOUT: int = 10             # Timeout (s) before a dead peer is dropped
WS_HANDSHAKE_TIMEOUT: int = 10                    # Timeout (s) for the WS auth handshake (brain + client sides)
WEB_RELAY_DEFAULT_PORT: int = 8443                # Default relay port when USE_WEB_SERVER has no explicit port
# The brain->relay link fails CLOSED unless full CA verification (True) or a usable cert pin is
# configured - no silent CERT_NONE fallback. Pin format: "sha256/<base64-of-DER>" or a path to
# the relay's .pem/.crt; stronger than CA verification for a self-signed relay cert.
WEB_RELAY_VERIFY_SSL_CERTS: bool = False          # Full CA verification of the relay TLS cert (Let's Encrypt); keep True in production
WEB_RELAY_CERT_PIN_FINGERPRINT: str = ""          # SHA-256 pin of the relay certificate (empty = use WEB_RELAY_VERIFY_SSL_CERTS behavior)
COOLEMS_RECONNECT_MIN_DELAY: float = 1.0          # Min delay between relay reconnect attempts (s)
COOLEMS_RECONNECT_MAX_DELAY: float = 30.0         # Max delay between relay reconnect attempts (s)

# --- Direct WebSocket Mode (PC-to-PC encrypted, no relay server needed) ---
COOLEMS_DIRECT_WS_PORT: int = 8080        # Port for direct WebSocket server (TLS always ON)
COOLEMS_DIRECT_WS_CERT_PATH: str = ""     # SSL cert file (empty = auto-generated self-signed)
COOLEMS_DIRECT_WS_KEY_PATH: str = ""      # SSL key file (empty = auto-generated self-signed)

# --- Llama Server (legacy single instance + spawn defaults) ---
LLAMA_SERVER_PORT: int = 5000                       # TCP port for auto-started llama-server (fallback default when llama_servers.json is missing/corrupt)
LLAMA_URL: str = f"http://localhost:{LLAMA_SERVER_PORT}"  # DERIVED from LLAMA_SERVER_PORT (single knob)
MODEL_NAME: str = ""                                # Empty = load whatever config/.last_model_loaded.json says
LLAMA_SERVER_THREADS: int = 8                       # CPU threads for auto-started llama-server
LLAMA_SERVER_GPU_LAYERS: int = 99                   # GPU layers to offload (99 = all)
LLAMA_SERVER_PARALLEL: int = 1                      # Default slots for a local instance without per-entry "concurrency"
LLAMA_MAX_CONCURRENCY: int = 8                      # Hard ceiling per llama instance (1..8)
LLAMA_SERVER_CACHE_RAM: int = 4096                  # Max RAM (MB) for KV cache (prevents OOM on tool calls)
LLAMA_SERVER_STARTUP_WAIT_SEC: int = 2              # Sleep (s) between llama health checks
LLAMA_SERVER_MODEL_LOAD_BUDGET_SEC: int = 240       # Model-load wait budget after /health is up (s). CLIENT MODEL_SWITCH_MAX_WAIT_SEC must stay ABOVE this value.
LLAMA_MODEL_STATE_TTL_SEC: int = 60                 # How long the in-memory "which model is loaded" state may be trusted without an HTTP round-trip (auto-switch optimization)
LLAMA_STREAM_STALL_TIMEOUT_SEC: int = 90            # Max silence (s) between SSE chunks before aborting the request as stalled
LLAMA_AUTO_RESTART_ON_STALL: bool = True            # Kill + restart llama-server after a stall (self-heal)

# Dedicated OCR instance: transcribe_image can spin up its own GLM-OCR + mmproj here and keep it warm.
LLAMA_OCR_SERVER_PORT: int = 5010          # TCP port for the dedicated OCR llama-server
LLAMA_OCR_CTX_SIZE: int = 32768            # Context tokens for the OCR instance
LLAMA_OCR_UNLOAD_AFTER_USE: bool = False   # True = unload right after every successful transcribe_image call; False = keep warm# --- Llama server flags / generation defaults ---
LLAMA_SERVER_CACHE_TYPE_K: str = "q8_0"    # KV key cache quantization
LLAMA_SERVER_CACHE_TYPE_V: str = "q8_0"    # KV value cache quantization
LLAMA_SERVER_FLASH_ATTN: str = "on"        # Flash attention (~30% VRAM savings + speed boost)
LLAMA_SERVER_NO_MMAP: bool = False         # Disable memory-mapped file loading
LLAMA_SERVER_NO_WARMUP: bool = False       # Disable server warmup
LLAMA_SERVER_JINJA: bool = False           # Disable Jinja template processing
LLAMA_SERVER_FIT: str = "on"               # 'on' adjusts unset args to fit device memory, 'off' disables
LLAMA_SERVER_TEMP: float = 0.6             # Generation temperature (single source of truth for default temp)
LLAMA_SERVER_REPEAT_PENALTY: float = 1.1   # Repeat penalty for generation
LLAMA_SERVER_MAX_NEW_TOKENS: int = 32768   # Max new tokens per request (CONTEXT-GUARD clamps it down when free context room is smaller)
LLAMA_MIN_SAFE_MAX_TOKENS: int = 2048      # CONTEXT-GUARD floor: never clamp output below this

# --- MTP (Multi-Token Prediction) speculative decoding, auto-detected for MTP models ---
LLAMA_SERVER_MTP_ENABLED: bool = True              # Auto-enable MTP for MTP models
LLAMA_SERVER_SPEC_TYPE: str = "draft-mtp"          # Speculative decoding type
LLAMA_SERVER_SPEC_DRAFT_N_MAX: int = 4             # Draft tokens for MTP (2-3 recommended)
LLAMA_SERVER_SPEC_DRAFT_N_MIN: int = 0             # Min draft tokens
LLAMA_SERVER_SPEC_DRAFT_P_SPLIT: float = 0.10      # Speculative split probability
LLAMA_SERVER_SPEC_DRAFT_P_MIN: float = 0.3         # Min speculative prob (greedy, default=0.0)

# --- Reasoning / Thinking Mode ---
LLAMA_SERVER_REASONING: bool = False                # Enable reasoning/thinking mode
LLAMA_SERVER_REASONING_BUDGET: int = 256            # Token budget for reasoning
LLAMA_SERVER_PRESERVE_THINKING: bool = False        # Preserve thinking in output
LLAMA_THINKING_BUDGET: dict = {"low": 512, "medium": 1536, "high": 4096}  # Per-level thinking token caps; sent as chat_template_kwargs.thinking_budget only when the model's template declares it. Overridable per entry via a "thinking" block in llama_servers.json.

# --- Strata Backend (SERVER_BACKEND = "strata") - attach-only OpenAI-compatible endpoint ---
STRATA_SERVER_PORT: int = 8081                            # TCP port of Strata's inference endpoint (must match config/strata_servers.json)
STRATA_URL: str = f"http://localhost:{STRATA_SERVER_PORT}"  # DERIVED from STRATA_SERVER_PORT (single knob)
STRATA_API_KEY: str = ""                                  # Bearer fallback key; precedence: strata_servers.json 'api_key' > this value > env STRATA_API_KEY. Never commit a real key.

# --- DeepSeek Backend (SERVER_BACKEND = "deepseek") - hosted OpenAI-compatible API ---
DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"       # DeepSeek API base URL (no trailing slash)
DEEPSEEK_API_KEY: str = ""                                # Bearer fallback key; precedence: deepseek_servers.json 'api_key' > this value > env DEEPSEEK_API_KEY. Never commit a real key.
DEEPSEEK_MAX_NEW_TOKENS: int = 32768                      # Output ceiling per request (context guard clamps it down when the prompt leaves less room)

# --- OpenAI Backend (SERVER_BACKEND = "openai") - hosted OpenAI-compatible API ---
OPENAI_BASE_URL: str = "https://api.openai.com/v1"        # OpenAI API base URL (includes /v1, no trailing slash)
OPENAI_API_KEY: str = ""                                  # Bearer fallback key; precedence: openai_servers.json 'api_key' > this value > env OPENAI_API_KEY. Never commit a real key.
OPENAI_MAX_NEW_TOKENS: int = 32768                        # Output ceiling per request (context guard clamps it down when the prompt leaves less room)

# --- Chrome CDP (Browser Debugging) ---
CHROME_CDP_PORT: int = 9222                               # Chrome DevTools Protocol debugging port

# --- Local CLIENT Web UI Port (mirror of CLIENT/client_config/config.py CLIENT_UI_PORT - change both together) ---
CLIENT_UI_PORT: int = 8000

# --- Provider Defaults ---
PROVIDER_DEFAULT_TIMEOUT: int = 9300            # HTTP timeout (s) for provider API calls (single source of truth)
PROFILE_DEFAULT_RATE_LIMIT: int = 30            # Fallback msg/sec when a profile in profiles.json has no max_rate_limit

# --- Streaming Buffer ---
STREAM_BUFFER_SIZE_CHARS: int = 350             # Max chars before flushing response buffer
STREAM_BUFFER_SIZE_MSGS: int = 25               # Max chunks before flushing buffer
STREAM_BUFFER_TIMEOUT_SEC: float = 0.15         # Max hold time (s) before flushing buffer

# --- Provider Health ---
HEALTH_CHECK_TIMEOUT: int = 5                   # HTTP timeout (s) for health checks
HEALTH_CHECK_INTERVAL_SEC: int = 30             # Seconds between health re-evaluations
PROVIDER_STARTUP_TIMEOUT: int = 260             # Max health-check attempts on startup

# --- Chat Request Queue (FIFO per model group; free worker slots pick requests up) ---
QUEUE_MAX_PENDING: int = 32                     # Max requests waiting PER MODEL GROUP
QUEUE_FULL_GRACE_SEC: float = 5.0               # Wait for queue space before answering retryable "server is full"
QUEUE_FULL_RETRY_AFTER_SEC: int = 60            # Retry-After hint sent to the client on a full-queue rejection
QUEUE_MODEL_WAIT_SEC: int = 120                 # Model configured but ALL its nodes down -> retryable error after this
QUEUE_STATS_LOG_INTERVAL_SEC: int = 15          # Queue-stats heartbeat interval (INFO only on change; 0 = disabled)

# --- OCR / Timeouts ---
OCR_TIMEOUT: int = 120                          # Timeout (s) for OCR API
OCR_MAX_TOKENS: int = 4096                      # Max tokens for OCR model# --- Web Search ---
WEB_SEARCH_DEFAULT_MAX_RESULTS: int = 20        # Max search results returned
WEB_SEARCH_DDGS_DEFAULT_RESULTS: int = 5        # Default DDGS results fetched
WEB_SEARCH_WIKIPEDIA_TIMEOUT: int = 15          # Timeout (s) for Wikipedia API
WEB_SEARCH_DDGS_TIMEOUT: int = 20               # Timeout (s) for DuckDuckGo HTML
WEB_SEARCH_BING_TIMEOUT: int = 15               # Timeout (s) for Bing HTML
WEB_SEARCH_SEARXNG_TIMEOUT: int = 15            # Timeout (s) for SearXNG HTML
WEB_SEARCH_RESULT_SNIPPET_CHARS: int = 200      # Max chars per result snippet
WEB_SEARCH_OVERALL_DEADLINE_SEC: int = 12       # One shared deadline for a whole web_search call (providers run concurrently)
WEB_SEARCH_OUTPUT_MAX_CHARS: int = 8000         # Report size sent to the model (full report spills to .temp/spill/ with a locator)
WEB_SEARCH_SEARXNG_INSTANCES: list = [
    "https://searx.be",
    "https://search.bus-hit.me",
    "https://search.rowie.at",
    "https://searx.fmac.xyz",
    "https://searx.privacydev.net",
    "https://searx.tiegeek.fr",
]

# --- File Handling (shipped to CLIENT tools via config_constants) ---
FILE_EXEC_OUTPUT_TRUNCATE_CHARS: int = 10000    # Max python_exec output chars
FILE_EXEC_ERROR_TRUNCATE_CHARS: int = 2000      # Max python_exec error chars
FILE_EXEC_TIMEOUT: int = 300                    # Timeout (s) for python_exec (5 minutes)

# --- Image Generation (shipped to CLIENT tools via config_constants) ---
IMAGE_SUBPROCESS_TIMEOUT: int = 300             # Max wait (s) for image gen subprocess
IMAGE_SUBPROCESS_TIMEOUT_OFFLOAD: int = 1800    # Max wait (s) for GPU-offloaded tiers (slower warm-up + multi-GB first-run download safety net)
# Pin the image-gen model line instead of auto-classifying by probed VRAM:
#   'auto' = classify by GPU VRAM | 'high' = Qwen-Image fp8 + cpu offload (>= 24 GB card)
#   'mid'  = Z-Image-Turbo fp8 (~9 steps, ~17 GB peak) | 'low' = SANA-Sprint + cpu offload (~5.3 GB peak)
# If the probed GPU has less VRAM than the pinned tier's minimum, generate_image falls back to
# the auto-classified tier instead of OOMing (logged loudly).
IMAGE_GEN_TIER_OVERRIDE: str = "low"
TOOLS_BOOTSTRAP_TIMEOUT_SEC: int = 10800        # Max wait (s) for a self-unpacking tool's first-run setup (venv + pip install + large model download; 3h safety net)


# ---------------------------------------------------------------------------
# Derived helpers
# ---------------------------------------------------------------------------

def get_api_url() -> str:
    """Return the API URL for the currently selected provider.

    coolems_server picks its local LLM engine from SERVER_BACKEND: "llama"/"dynamic" -> LLAMA_URL,
    "strata" -> STRATA_URL, "deepseek" -> DEEPSEEK_BASE_URL, "openai" -> OPENAI_BASE_URL."""
    if PROVIDER in ("llama", "coolems_server"):
        if SERVER_BACKEND == "strata":
            return STRATA_URL
        if SERVER_BACKEND == "deepseek":
            return DEEPSEEK_BASE_URL
        if SERVER_BACKEND == "openai":
            return OPENAI_BASE_URL
        return LLAMA_URL
    elif PROVIDER == "coolems_client":
        return ""  # Client connects via encrypted WebSocket, no local API URL needed
    raise ValueError(f"Unknown provider: {PROVIDER}")


def set_server_backend(name: str) -> None:
    """Runtime override of the local LLM engine ("llama" | "strata" | "deepseek" | "openai" | "dynamic").

    code.py calls this when the CLI names the engine explicitly. Both copies are updated:
    get_api_url() reads this module's global while app code reads config.SERVER_BACKEND from
    the package re-export.
    """
    global SERVER_BACKEND
    SERVER_BACKEND = name
    try:
        import config as _pkg
        _pkg.SERVER_BACKEND = name
    except Exception:  # pragma: no cover - defensive
        pass# ---------------------------------------------------------------------------
# Backend-instance loaders (config/_instances/ subpackage) - thin wrappers that inject
# this module's tuning constants so the loaders stay free of circular imports. The loader
# functions and dataclasses are also re-exported here for `from config.config import ...`.
# ---------------------------------------------------------------------------

from ._instances.base import LlamaServerInstance  # noqa: F401,E402  (re-export for `from config.config import ...`)
from ._instances.hosted import HostedApiServerInstance  # noqa: F401,E402
from ._instances.llama import (LLAMA_SERVERS_FILE, get_llama_server_instances as _load_llama)  # noqa: F401,E402
from ._instances.strata import (STRATA_SERVERS_FILE, StrataServerInstance,  # noqa: F401,E402
                                get_strata_server_instances as _load_strata, strata_auth_headers)  # noqa: F401
from ._instances.deepseek import (DEEPSEEK_SERVERS_FILE, DeepSeekServerInstance, deepseek_auth_headers,  # noqa: F401,E402
                                  get_deepseek_server_instances as _load_deepseek)
from ._instances.openai_backend import (OPENAI_SERVERS_FILE, OpenAIServerInstance, openai_auth_headers,  # noqa: F401,E402
                                        get_openai_server_instances as _load_openai)


def get_llama_server_instances(path: Optional[str] = None) -> list[LlamaServerInstance]:
    """Fresh read + validation of config/llama_servers.json (see config/_instances/llama.py)."""
    return _load_llama(LLAMA_SERVER_PORT, LLAMA_SERVER_PARALLEL, LLAMA_MAX_CONCURRENCY, path=path)


def get_strata_server_instances(path: Optional[str] = None) -> list[StrataServerInstance]:
    """Fresh read + validation of config/strata_servers.json (see config/_instances/strata.py)."""
    return _load_strata(STRATA_SERVER_PORT, STRATA_API_KEY, LLAMA_SERVER_PARALLEL,
                        LLAMA_MAX_CONCURRENCY, path=path)


def get_deepseek_server_instances(path: Optional[str] = None) -> list[DeepSeekServerInstance]:
    """Fresh read + validation of config/deepseek_servers.json (see config/_instances/deepseek.py)."""
    return _load_deepseek(DEEPSEEK_API_KEY, LLAMA_SERVER_PARALLEL, LLAMA_MAX_CONCURRENCY, path=path)


def get_openai_server_instances(path: Optional[str] = None) -> list[OpenAIServerInstance]:
    """Fresh read + validation of config/openai_servers.json (see config/_instances/openai_backend.py)."""
    return _load_openai(OPENAI_API_KEY, LLAMA_SERVER_PARALLEL, LLAMA_MAX_CONCURRENCY, path=path)