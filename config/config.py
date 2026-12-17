"""COOLEMS SERVER configuration - single source of truth for server-side values.

Values are set here directly (no env-var overrides in this file). WEB_RELAY_* constants
are mirrored in web_server_relay/index.php, a standalone PHP deploy that cannot import
this package - keep them identical. Values consumed by CLIENT-side tools must be listed
in app/providers/coolems/tool_scanner.extract_config_constants().NEEDED_CONSTANTS so the
SERVER value reaches the client.
"""

import json as _json
import logging as _logging
import os
from dataclasses import dataclass as _dataclass
from typing import Optional
from urllib.parse import urlparse


# --- Context / Token Limits ---
CONTEXT_WINDOW_TOKENS: int = 185000             # Total token budget for model context (fallback)
# MUST equal the --ctx-size the deployed llama-server actually runs with (it is started from this
# value by command_builder.py). Raising it here without a matching restart + VRAM check silently
# desyncs client trim math / auth_ok context_window from reality - that drift caused the 2026-08-16
# truncated tool-call crash (see plan_20260817_trace_fix.md).
# (2026-10 fleet / 2026-11 strata) Per-backend context wins over this number: the registry reads the
# real ctx/slot from llama_servers.json or from the backend's /props, and the worker sets
# req.context_window from it, so a smaller node (e.g. Strata below this window) is still trimmed
# correctly. This value is what a backend WITHOUT a reported ctx/slot, and the CLIENT's auth_ok
# budget, see. To actually run 185000 on Strata, start Strata itself with --max-context 185000 -
# Jack never resizes a backend it only attaches to.

# (2026-12 context overflow) Agentic/tool turns need room for the system prompt + tool schema
# + the user message; a node with fewer tokens per slot can never serve one. Nodes below this
# floor stay usable for simple non-tool chats but are refused up front for tool requests.
MIN_AGENTIC_CONTEXT_TOKENS: int = 8192

# --- Provider / Model ---
PROVIDER: str = "coolems_server"                        # Relay mode for server
# LLM engine behind coolems_server (2026-12 engine list: local | deepseek | openai | dynamic):
#   "local"     -> every LOCAL endpoint at once: llama.cpp instances (llama_servers.json) and
#                  Strata endpoints (strata_servers.json) merged into one local fleet. Local
#                  llama entries are spawned/attached like before; Strata entries are attach-only
#                  (the brain never spawns or kills Strata - it attaches with STRATA_API_KEY).
#   "deepseek"  -> DeepSeek's hosted OpenAI-compatible API (config/deepseek_servers.json).
#                  Attach-only: no process, no model loading; every request carries a Bearer
#                  key. The payload is transformed to DeepSeek's shape and the response back to
#                  ours (app/providers/deepseek/).
#   "openai"    -> OpenAI's hosted API (config/openai_servers.json). Same attach-only contract
#                  as DeepSeek: OpenAI-compatible wire, Bearer key per request, models from
#                  GET /v1/models, reasoning via reasoning_effort (app/providers/openai/).
#   "dynamic"   -> ALL of the above at once: the registry merges local (llama + strata) +
#                  deepseek + openai endpoints into one fleet and the picker lists every model
#                  any endpoint serves (a model with no healthy node is shown disabled/gray in
#                  the client).
# Legacy values "llama" / "strata" are still accepted and normalized to "local"
# (normalize_server_backend is the single place that does it).
SERVER_BACKEND: str = "dynamic"                           # local | deepseek | openai | dynamic (legacy llama/strata -> local)

# NOTE: the providers directory is NOT a constant here - it lives in config/provider_dir.json
# ("providers_dir", "" = <SERVER root>/providers); app/paths.py get_providers_dir() reads it.

# --- Logging Verbosity (3 levels; app/logging_config.py reads this) ---
#   "min"  -> ERRORS ONLY (nothing else is even created: root logger sits at ERROR)
#   "med"  -> min + WARNINGS + lifecycle events: connected/authenticated/listening/ready,
#             boot and shutdown milestones (the messages worth seeing without noise)
#   "full" -> EVERYTHING (every INFO/DEBUG line - debugging mode)
# Override per-run WITHOUT editing code: env COOLEMS_LOG_MODE=min|med|full or CLI log=<mode>.
# Legacy names still work: "base" = min, "mid" = med.
LOG_MODE: str = "med"

# --- Coolems Distributed Provider Configuration ---
COOLEMS_SERVER_HOST: str = "0.0.0.0"                    # Host for coolems_server listener (0.0.0.0 = all interfaces including localhost)

# --- Web Relay / Direct WS Connection Constants (shared with CLIENT + relay) ---
# NOTE: the WEB_RELAY_* / WS_HANDSHAKE_TIMEOUT values below must stay in sync with
# web_server_relay/index.php (single-file pure-PHP relay — standalone deploy).
# PROTOCOL VERSION (2026-08-20): version of the SERVER <-> WEB RELAY WebSocket handshake.
# Carried in the brain's auth frame to the relay ("protocol_version") and echoed back in
# the relay's auth_ok. Both ends MUST agree; a mismatch is rejected with an actionable
# error instead of silent misbehavior. Bump when adding/removing message types or
# changing field semantics of that link.
# (2026-09-08) v3: additive optional frame types queue_status / queue_start.
# (2026-09-23) v4: relays forward each client's API key + email in 'client_connected' so
# the BRAIN authenticates every relayed client against its OWN config/.api_keys.json.
# NOTE: the CLIENT <-> SERVER link carries NO protocol_version. The CLIENT version is the
# SERVER-computed hash of its CLIENT folder (app/client_dist/version.py).
PROTOCOL_VERSION: int = 5

USE_WEB_SERVER: Optional[str] = None        # Web relay address "host:port" (None = direct WS mode on LAN)
WEB_RELAY_MAX_MESSAGE_SIZE: int = 1048576 * 10          # 10 MB max WebSocket message size
WEB_RELAY_HEARTBEAT_INTERVAL: int = 30        # Ping interval (seconds) for keep-alive
WEB_RELAY_HEARTBEAT_TIMEOUT: int = 10         # Timeout (s) before a dead peer is dropped
WS_HANDSHAKE_TIMEOUT: int = 10               # Timeout (s) for the WS auth handshake (brain + client sides)
WEB_RELAY_DEFAULT_PORT: int = 8443           # Default relay port when USE_WEB_SERVER has no explicit port

# (2026-09-23) The brain->relay link is internet-facing: in relay mode the transport layer
# FAILS CLOSED unless either full CA verification (True - Let's Encrypt etc.) or a usable
# cert pin below is configured. No silent CERT_NONE fallback for relay connections anymore.
WEB_RELAY_VERIFY_SSL_CERTS: bool = False      # Full CA verification of the relay TLS cert (Let's Encrypt). Keep True in production; leave False only when WEB_RELAY_CERT_PIN_FINGERPRINT is set - otherwise relay connections are refused (fail-closed)

# (2026-09-01 S3) Certificate PINNING for the brain->relay link. Stronger than full CA
# verification for a self-signed relay cert: TLS still encrypts, but trust is an EXACT
# SHA-256 fingerprint of the relay's certificate -- any other cert (even CA-signed) fails
# the handshake before a byte of auth data flows. Leave empty to keep the legacy
# WEB_RELAY_VERIFY_SSL_CERTS behavior. Accepted formats: "sha256/<base64-of-DER>" or a
# path to the relay's .pem/.crt (fingerprinted at startup). To obtain it once from a
# trusted network:  openssl s_client -connect <relay>:<port> </dev/null | openssl x509 -outform DER | sha256sum
WEB_RELAY_CERT_PIN_FINGERPRINT: str = ""

# (2026-11-07) The LICENSE endpoint (https://coolems.com) has NO cert-pin knob on purpose.
# It is a public CA-signed host (Let's Encrypt), so trust = the system CA bundle + hostname
# verification (app/license_server.py::_build_ssl_context). A leaf SHA-256 pin would break
# every license check at each ~90-day LE rotation, and issuer-level pinning is not
# enforceable in this CPython/OpenSSL build (ssl exposes only the leaf; verify_callback is
# unreliable — see app/providers/coolems/ssl_pinning.py header). Cert pinning stays for the
# SELF-SIGNED relay link (WEB_RELAY_CERT_PIN_FINGERPRINT), where it is the right tool.
COOLEMS_RECONNECT_MIN_DELAY: float = 1.0      # Min delay between reconnect attempts (seconds)
COOLEMS_RECONNECT_MAX_DELAY: float = 30.0     # Max delay between reconnect attempts (seconds)

# --- Direct WebSocket Mode (PC-to-PC encrypted, no relay server needed) ---
COOLEMS_DIRECT_WS_PORT: int = 8080               # Port for direct WebSocket server (TLS always ON)
COOLEMS_DIRECT_WS_CERT_PATH: str = ""            # Path to SSL cert file (leave empty for auto-generated self-signed)
COOLEMS_DIRECT_WS_KEY_PATH: str = ""             # Path to SSL key file (leave empty for auto-generated self-signed)
# --- Llama Server Port (single source of truth for the legacy single-instance port) ---
# (2026-10-02 port-config fix) The port lives in EXACTLY ONE place: LLAMA_SERVER_PORT below.
# LLAMA_URL is DERIVED from it so the two can never desync. Multi-instance setups
# use config/llama_servers.json instead (see get_llama_server_instances()).
LLAMA_SERVER_PORT: int = 5000                           # TCP port for auto-started llama-server (legacy single instance)

LLAMA_URL: str = f"http://localhost:{LLAMA_SERVER_PORT}"  # llama.cpp server base URL - DERIVED from LLAMA_SERVER_PORT (single knob)
# The loaded model is NO LONGER hardcoded here (the old value was a dead Ollama-style
# reference that matched nothing on disk). Source of truth for the active model:
# config/.last_model_loaded.json - written by app/providers/llama/model_persistence.py
# after every verified launch/switch; read back on startup (see server.start_server()).
MODEL_NAME: str = ""  # empty = "load whatever .last_model_loaded.json says"

# --- Strata Backend (2026-11): SERVER_BACKEND = "strata" ---
# Strata is a SEPARATE local app that serves an OpenAI-compatible (llama.cpp-shaped)
# HTTP endpoint. The SERVER only talks to it over HTTP: no spawn, no kill, no model
# loading - Strata owns the process and the model. Every request carries a Bearer token.
# Must be the port of the Strata endpoint in config/strata_servers.json - the registry
# probes those entries, this URL is what the relay itself talks to. Same port on both
# sides, or the relay probes a port nothing serves (ConnectError: "Strata is not running")
# while the registry happily reports a healthy node. 8081 = ZZZ_STRATA_CLI.bat in the
# Strata model root (0.0.0.0, no API key); the Strata app's own endpoint is 18500.
STRATA_SERVER_PORT: int = 8081                          # TCP port of Strata's inference endpoint
STRATA_URL: str = f"http://localhost:{STRATA_SERVER_PORT}"  # Strata base URL - DERIVED from STRATA_SERVER_PORT (single knob)
# Bearer token for /props, /v1/models and /v1/chat/completions (/health needs none).
# Precedence: strata_servers.json entry 'api_key' > this value > env STRATA_API_KEY.
# Leave empty here and put the real key in config/strata_servers.json (gitignored) or in
# the environment - never commit a real key.
STRATA_API_KEY: str = ""
# NOTE: model routing uses the id Strata reports in /props (its model_alias). The CLIENT
# picker is built from that id, so clients never send Strata's /v1/models aliases; an alias
# sent by hand would route to a model group with no workers.

# --- DeepSeek Backend (2026-11): SERVER_BACKEND = "deepseek" ---
# DeepSeek is a HOSTED OpenAI-compatible API (https://api.deepseek.com). Like Strata the
# brain only talks HTTP: no spawn, no kill, no model loading. Every request carries a Bearer
# key; the request body is transformed to DeepSeek's shape (thinking/reasoning_effort instead
# of chat_template_kwargs, no top_k/min_p/presence_penalty) and the SSE response back to our
# shape (delta.reasoning_content -> {type:"thinking"} frames, usage -> TokenStats).
# Models come from GET /models and are the routing keys (deepseek-flash, deepseek-v4-pro),
# so the CLIENT picker lists exactly what the account serves and switching = picking another id.
DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"      # DeepSeek API base URL (no trailing slash)
# Bearer key for /models and /v1/chat/completions.
# Precedence: deepseek_servers.json entry 'api_key' > this value > env DEEPSEEK_API_KEY.
# Leave empty here and put the real key in config/deepseek_servers.json (gitignored) or in
# the environment - never commit a real key.
DEEPSEEK_API_KEY: str = ""
# Output ceiling per request. DeepSeek reports max_output_tokens 393216 per model; the
# context guard clamps it down when the prompt leaves less room (see deepseek/streaming.py).
DEEPSEEK_MAX_NEW_TOKENS: int = 32768

# --- OpenAI Backend (2026-11): SERVER_BACKEND = "openai" ---
# OpenAI is a HOSTED OpenAI-compatible API (https://api.openai.com/v1). Same attach-only
# contract as DeepSeek: no spawn, no kill, no model loading; every request carries a Bearer
# key. Models come from GET /v1/models and are the routing keys (gpt-4o, gpt-5, o3, ...);
# /v1/models reports no per-model metadata, so context/vision/effort come from a small
# static table in app/providers/openai/models.py with safe defaults for unknown ids.
# Reasoning is sent as reasoning_effort (o-series: top-level, gpt-5: text.reasoning_effort);
# o-series models reject temperature/top_p, so the payload drops them there.
OPENAI_BASE_URL: str = "https://api.openai.com/v1"        # OpenAI API base URL (includes /v1, no trailing slash)
# Bearer key for /models and /chat/completions.
# Precedence: openai_servers.json entry 'api_key' > this value > env OPENAI_API_KEY.
# Leave empty here and put the real key in config/openai_servers.json (gitignored) or in
# the environment - never commit a real key.
OPENAI_API_KEY: str = ""
# Output ceiling per request; the context guard clamps it down when the prompt leaves less
# room (see openai/streaming.py).
OPENAI_MAX_NEW_TOKENS: int = 32768

# --- Chrome CDP (Browser Debugging) ---
CHROME_CDP_PORT: int = 9222                           # Chrome DevTools Protocol debugging port

# --- Local CLIENT Web UI Port ---
# HTTP port of the local CLIENT web UI. Defined in BOTH config packages on purpose:
# SERVER root code.py launches CLIENT with it; CLIENT/entry/cli_parser.py uses it as its
# --port default (CLIENT/client_config/config.py holds the client-side copy). Change ONE, change
# the other - the two copies must stay equal.
CLIENT_UI_PORT: int = 8000

# --- Provider Defaults ---
PROVIDER_DEFAULT_TIMEOUT: int = 9300                    # HTTP timeout (s) for provider API calls (single source of truth)
PROFILE_DEFAULT_RATE_LIMIT: int = 30                    # Fallback msg/sec when a profile in profiles.json has no max_rate_limit

# --- Streaming Buffer ---
STREAM_BUFFER_SIZE_CHARS: int = 350                     # Max chars before flushing response buffer
STREAM_BUFFER_SIZE_MSGS: int = 25                       # Max chunks before flushing buffer
STREAM_BUFFER_TIMEOUT_SEC: float = 0.15                 # Max hold time (s) before flushing buffer

# --- Provider Health ---
HEALTH_CHECK_TIMEOUT: int = 5                           # HTTP timeout (s) for health checks
HEALTH_CHECK_INTERVAL_SEC: int = 30                     # Seconds between health re-evaluations
PROVIDER_STARTUP_TIMEOUT: int = 260                      # Max health-check attempts on startup

# --- Llama Server Configuration ---
LLAMA_SERVER_THREADS: int = 8                           # CPU threads for auto-started llama-server
LLAMA_SERVER_GPU_LAYERS: int = 99                       # GPU layers to offload (99 = all)
# (2026-09-08 multi-chat): the LIVE list of llama servers we create is the hand-editable
# config/llama_servers.json (see get_llama_server_instances() below). LLAMA_SERVER_PORT now
# only serves as the FALLBACK default when that file is missing/corrupt, so a fresh checkout
# behaves exactly like before. Edit llama_servers.json to add more instances (other ports on
# this machine or remote LAN machines); changes take effect on the next SERVER boot.

# --- Chat Request Queue (2026-09-08 multi-chat; per-model groups 2026-10) ---
# Every chat request lands in the FIFO queue of its MODEL GROUP; free worker slots pick them up.
QUEUE_MAX_PENDING: int = 32                             # Max requests waiting PER MODEL GROUP (Qwen 32 + Gemma 32 ...)
# (2026-10 fleet) A full group does NOT reject instantly: we wait this long for one of its
# slots to free, then answer with a RETRYABLE "server is full" error. No penalty, no ban,
# no backoff lock - the client simply resends. This wait is also the natural retry spacing.
QUEUE_FULL_GRACE_SEC: float = 5.0                       # Max wait for queue space before answering "server is full"
QUEUE_FULL_RETRY_AFTER_SEC: int = 60                    # Hint sent to the client (seconds) on a full-queue rejection
QUEUE_MODEL_WAIT_SEC: int = 120                         # Model configured but ALL its nodes down -> retryable error after this
# (2026-09-10 log-noise fix) Seconds between queue-stats CHECKS. An INFO line is logged only when the
# snapshot CHANGES vs the previous check (first tick = baseline); unchanged idle ticks go to DEBUG and stay
# silent by default. 0 = disabled entirely.
QUEUE_STATS_LOG_INTERVAL_SEC: int = 15                  # Queue-stats heartbeat interval, see comment above
# (2026-12 boot speed) The WS port is now bound BEFORE the chat queue + fleet discovery exist.
# A chat request that arrives inside that warm-up window waits here for the queue instead of
# being answered with an "internal error" frame.
QUEUE_READY_WAIT_SEC: int = 20                          # Max wait for the server warm-up to publish the chat queue
# (2026-08-26) Dedicated OCR instance: the main chat server may run a non-vision model,
# so transcribe_image can spin up its own GLM-OCR + mmproj on this side port and keep it warm.
LLAMA_OCR_SERVER_PORT: int = 5010                      # TCP port for the dedicated OCR llama-server
LLAMA_OCR_CTX_SIZE: int = 32768                       # Context tokens for the OCR instance (images + 4k output fit easily; keeps VRAM low)
# (2026-08-27) After a SUCCESSFUL transcription on the dedicated OCR instance, terminate it again to
# free its VRAM. True = unload right after every successful transcribe_image call (next use pays the
# cold-start cost of a few seconds); False = keep the process warm so back-to-back OCR calls are instant.
LLAMA_OCR_UNLOAD_AFTER_USE: bool = False              # Unload dedicated OCR llama-server after each successful tool use
LLAMA_SERVER_STARTUP_WAIT_SEC: int = 2                  # Sleep (s) between llama health checks
# (2026-09-09 switch-timeout fix) How long (s) to wait for the model to ACTUALLY LOAD after /health
# comes up, in BOTH start_server() and the (removed) reload path. Sized for a COLD load of a ~23 GB 27B-class
# GGUF on consumer hardware: warm loads finish in ~20-90 s, but cold page cache + MTP draft-context init
# can need several minutes. The old hardcoded 120 s (60 x 2s) killed the new server mid-load during a
# model switch and left the instance with no model at all. NOTE: CLIENT MODEL_SWITCH_MAX_WAIT_SEC
# (CLIENT/client_config/config.py, 300 s) must stay ABOVE this value + port-free wait margin.
LLAMA_SERVER_MODEL_LOAD_BUDGET_SEC: int = 240          # Model-load wait budget after /health is up (s)
    
# --- Llama Model State Cache (2026-08-18 AUTO-SWITCH optimization) ---
# How long (s) the in-memory "which model is loaded" state may be trusted WITHOUT an HTTP
# /v1/models round-trip. server.py marks it after every verified launch, so within this TTL
# chat requests pay ZERO extra latency for the auto-switch check.
LLAMA_MODEL_STATE_TTL_SEC: int = 60

# --- Llama Streaming Stall Detection (b10441 hang fix) ---
# If NO SSE chunk arrives from llama-server for this long, the request is
# considered stalled (server frozen / pipe deadlock). 90s covers even a very
# slow cold prefill of a ~50k-token prompt on consumer GPUs.
LLAMA_STREAM_STALL_TIMEOUT_SEC: int = 90                 # Max silence (s) between SSE chunks before aborting the request
LLAMA_AUTO_RESTART_ON_STALL: bool = True                 # Kill + restart llama-server after a stall (self-heal, like old code's auto-restart)

# --- Llama Server Optimization (Qwen3.6 / MoE) ---
# Based on research: aminrj.com, llama.cpp best practices
# These flags dramatically improve VRAM usage and throughput for Qwen3.6
LLAMA_SERVER_CACHE_TYPE_K: str = "q8_0"                 # KV key cache quantization q8_0 f16
LLAMA_SERVER_CACHE_TYPE_V: str = "q8_0"                 # KV value cache quantization
LLAMA_SERVER_FLASH_ATTN: str = "on"                     # Flash attention (~30% VRAM savings + speed boost)
LLAMA_SERVER_PARALLEL: int = 1                          # DEFAULT slots for a LOCAL instance without "concurrency"; also OCR
# (2026-10 fleet) Concurrency is now per instance: config/llama_servers.json "concurrency": N
# for LOCAL entries (we spawn them with --parallel N) and discovered from each REMOTE node's
# /props.total_slots (its node launcher owns the number). This cap is a sanity guard only.
# (2026-12-11) Was 8, which silently clamped a correctly configured `--parallel 10` endpoint
# back to 8 slots (capacity = min(configured, reported) then min(..., this)), so the picker
# showed "8 slot(s)" for a server that reported 10 and the 9th/10th slot were never used.
# Raise it here only together with the context math: --ctx-size is split across slots, so
# N slots means ctx/N per slot. Tool turns need MIN_AGENTIC_CONTEXT_TOKENS per slot, so the
# shipped Gemma-4-12B pair is -c 524288 with --parallel 16 (32768 each - 4x the floor).
# 32 stays the ceiling this guard allows: a wider run needs the ctx to grow with it.
LLAMA_MAX_CONCURRENCY: int = 32                         # Hard ceiling per llama instance (1..32)
LLAMA_SERVER_CACHE_RAM: int = 4096                      # Max RAM (MB) for KV cache (prevents OOM on tool calls)

# --- Rope scaling past the trained window ---
# The window the WEIGHTS were trained on (gemma4.context_length = 262144 in the shipped GGUF).
# --ctx-size above it asks the model for positions it has never seen, which produces noise, so
# app/providers/llama/command_builder.py adds rope scaling for exactly that case: yarn with
# factor = ctx-total / trained (the same rule Strata's own setup uses). A 1M run is therefore
# --ctx-size 1048576 --rope-scaling yarn --rope-scale 4 --yarn-orig-ctx 262144.
# VRAM is the second wall, and it is NOT linear with the window on this model: only the 8 global
# layers keep a full cache (the other 40 hold a 1024-token sliding window), so the cache costs
# ~11.5 KiB per extra token - 1M is ~12 GiB of KV on top of the 9.8 GB of weights, inside the
# 32 GB card with ~7 GiB to spare. "linear" is the alternative method; yarn is the default
# because it keeps the trained angles on the high-frequency pairs.
LLAMA_SERVER_ROPE_TRAINED_CTX: int = 262144             # positions the weights know; no scaling at or below
LLAMA_SERVER_ROPE_SCALING: str = "yarn"                 # "yarn" | "linear" - only used past the trained window

# --- Llama Server MTP (Multi-Token Prediction) Support ---
# For MTP models (e.g. Qwen3.6-27B-MTP), these params enable speculative decoding
# for >2x speedup. Auto-detected by server.py via model_utils._is_mtp_model(): first the
# 'MTP' filename heuristic, then a header scan of the .gguf itself (baked-in MTP tensors /
# '<arch>.nextn_predict_layers'), so files without 'MTP' in their name are handled too.
LLAMA_SERVER_MTP_ENABLED: bool = True                          # Auto-enable MTP for MTP models
LLAMA_SERVER_SPEC_TYPE: str = "draft-mtp"                      # Speculative decoding type
LLAMA_SERVER_SPEC_DRAFT_N_MAX: int = 4                         # Draft tokens for MTP (2-3 recommended)
LLAMA_SERVER_SPEC_DRAFT_N_MIN: int = 0                         # Min draft tokens (default 0)
LLAMA_SERVER_SPEC_DRAFT_P_SPLIT: float = 0.10                  # Speculative split probability
LLAMA_SERVER_SPEC_DRAFT_P_MIN: float = 0.3                     # Min speculative prob (greedy, default=0.0)

# --- Llama Server File Loading Flags ---
LLAMA_SERVER_NO_MMAP: bool = False           # Disable memory-mapped file loading
LLAMA_SERVER_NO_WARMUP: bool = False         # Disable server warmup
LLAMA_SERVER_JINJA: bool = False             # Disable Jinja template processing
LLAMA_SERVER_FIT: str = "on"                 # Fit mode: 'on' adjusts unset args to fit device memory, 'off' disables

# --- Server-Level Generation Defaults ---
LLAMA_SERVER_TEMP: float = 0.6               # Generation temperature (single source of truth for default temp)
LLAMA_SERVER_REPEAT_PENALTY: float = 1.1     # Repeat penalty for generation
LLAMA_SERVER_MAX_NEW_TOKENS: int = 32768     # Max new tokens per request (CONTEXT-GUARD clamps it down when free context room is smaller)
LLAMA_MIN_SAFE_MAX_TOKENS: int = 2048        # CONTEXT-GUARD floor: never clamp output below this. Was a hardcoded 1024, which was too small for a full multi-image answer (2026-09-10 truncation-loop fix).

# --- Reasoning / Thinking Mode ---
LLAMA_SERVER_REASONING: bool = False         # Enable reasoning/thinking mode
LLAMA_SERVER_REASONING_BUDGET: int = 256     # Token budget for reasoning
LLAMA_SERVER_PRESERVE_THINKING: bool = False # Preserve thinking in output
# Per-level reasoning token budget (2026-11-27): the level now also caps thinking tokens.
# Sent as chat_template_kwargs.thinking_budget only when the model's template declares it
# (ThinkingPolicy.budget); 0 disables that level's cap. Overridable per server with a
# "thinking": {"budgets": {...}} block in config/llama_servers.json.
LLAMA_THINKING_BUDGET: dict = {"low": 512, "medium": 1536, "high": 4096}

# --- Timeouts ---
OCR_TIMEOUT: int = 120                                  # Timeout (s) for OCR API

# --- OCR ---
OCR_MAX_TOKENS: int = 4096                              # Max tokens for OCR model

# --- Web Search ---
WEB_SEARCH_DEFAULT_MAX_RESULTS: int = 20                # Max search results returned
WEB_SEARCH_DDGS_DEFAULT_RESULTS: int = 5                # Default DDGS results fetched
WEB_SEARCH_WIKIPEDIA_TIMEOUT: int = 15                  # Timeout (s) for Wikipedia API
WEB_SEARCH_DDGS_TIMEOUT: int = 20                       # Timeout (s) for DuckDuckGo HTML
WEB_SEARCH_BING_TIMEOUT: int = 15                       # Timeout (s) for Bing HTML
WEB_SEARCH_SEARXNG_TIMEOUT: int = 15                    # Timeout (s) for SearXNG HTML
WEB_SEARCH_RESULT_SNIPPET_CHARS: int = 200              # Max chars per result snippet
# One shared deadline for a whole web_search call (2026-11-06 rewrite): every enabled
# provider runs concurrently, so the call is bounded by this instead of the sum of the
# per-engine timeouts (the old sequential chain could run minutes on dead engines).
WEB_SEARCH_OVERALL_DEADLINE_SEC: int = 12               # Overall web_search deadline (s)
# Report size sent to the model; the full report spills to .temp/spill/ with a locator.
WEB_SEARCH_OUTPUT_MAX_CHARS: int = 8000                 # Max chars of web_search output
WEB_SEARCH_SEARXNG_INSTANCES: list = [
    "https://searx.be",
    "https://search.bus-hit.me",
    "https://search.rowie.at",
    "https://searx.fmac.xyz",
    "https://searx.privacydev.net",
    "https://searx.tiegeek.fr",
]

# --- File Handling (shipped to CLIENT tools via config_constants) ---
FILE_EXEC_OUTPUT_TRUNCATE_CHARS: int = 10000            # Max python_exec output chars
FILE_EXEC_ERROR_TRUNCATE_CHARS: int = 2000              # Max python_exec error chars
FILE_EXEC_TIMEOUT: int = 300                            # Default timeout (s) for python_exec (5 minutes)
# (2026-12-15 M3) Upper bound for python_exec's own `timeout` argument (was a hard-coded
# 86400 s = 24 h inside the tool). Shipped to the CLIENT tool via config_constants.
FILE_EXEC_MAX_TIMEOUT: int = 3600
# (2026-12-09) SINGLE SOURCE OF TRUTH for the python_exec user-abort result marker.
# tools/exec_tools/python_exec.py (_format_aborted) STARTS the aborted result with this
# prefix; CLIENT/logic/tool_executor.py detects the abort with
# result_str.startswith(<same constant>) to push the chat notice. Both sides read this
# value (the tool via config_constants, the CLIENT via its mirrored client_config) -
# tweak it HERE (and mirror the new value in CLIENT/client_config/config.py), never in
# the two code files, or the abort detection silently breaks.
PYEXEC_ABORT_RESULT_PREFIX: str = "EXECUTION ABORTED BY USER"

# --- Image Generation (shipped to CLIENT tools via config_constants) ---
IMAGE_SUBPROCESS_TIMEOUT: int = 300                     # Max wait (s) for image gen subprocess
IMAGE_SUBPROCESS_TIMEOUT_OFFLOAD: int = 1800            # Max wait (s) for GPU-offloaded tiers (v21: the Qwen high tier streams a 20B MMDiT through CPU offload at every step; low tier likewise): slower warm-up + first-run multi-GB download safety net
# (2026-09-20 user-defined tier override) Pin the image-gen model line INSTEAD of letting
# generate_image auto-classify by probed VRAM:
#   'auto' = classify by GPU VRAM (high / mid / low - see tools/generate_tool TIER_MODELS)
#   'high' = Qwen/Qwen-Image fp8 + cpu offload (img2img via Qwen/Qwen-Image-Edit; needs a >= 24 GB card)
#   'mid'  = Z-Image-Turbo fp8, ~9 guidance-free steps (~17 GB peak resident, auto-offloaded below ~18 GB)
#   'low'  = SANA-Sprint + cpu offload (peak ~5.3 GB, resolution-clamped) - smallest model,
#            fastest generation and the smallest download even on a big card like a 5090.
# SAFETY: if the probed GPU has less VRAM than the pinned tier's minimum, generate_image
# falls back to the auto-classified tier instead of OOMing (logged loudly).
IMAGE_GEN_TIER_OVERRIDE: str = "low"
TOOLS_BOOTSTRAP_TIMEOUT_SEC: int = 10800                # Max wait (s) for a self-unpacking tool's first-run setup (venv create + pip install + large model download; 3h safety net so slow links can finish multi-GB downloads)


# Path to the hand-editable llama server instance list (single source of truth for which
# llama servers we create - see get_llama_server_instances()). The .example.json template is
# shipped; bootstrap.py seeds the real file from it at first boot. Gitignored: per-machine.
LLAMA_SERVERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "llama_servers.json")

# (2026-12 local_servers) ONE hand-editable list of local endpoints, shared by the llama and
# strata loaders (see the Servers tab -> "local_servers"). Each entry is
# {name, host, port, description?, api_key?, concurrency?, ctx_per_slot?}; "description" is a
# FREE-TEXT info label (llama / strata / basalt / anything) that has no effect on the loaders.
# When the file holds at least one entry the loaders read it instead of llama_servers.json /
# strata_servers.json; when it is missing or empty the old per-engine files stay in charge.
LOCAL_SERVERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_servers.json")

# (2026-10 fleet) Extra local directories scanned for .gguf models. Profiles no longer
# carry model folders (they authorize by FILENAME), so the scanner owns the search path:
# llama_server/models is always scanned (flat + one subfolder deep), plus the folder of
# the model persisted in .last_model_loaded.json, plus these optional absolute paths.
LLAMA_MODEL_DIRS: list = []

# --- Derived Helpers ---


def normalize_server_backend(name: str) -> str:
    """Canonical SERVER_BACKEND value: "local" | "deepseek" | "openai" | "dynamic".

    Legacy per-engine values "llama" and "strata" both mean "local" (all local endpoints -
    llama + strata - are one fleet now). Unknown values are returned unchanged so callers
    can reject them.
    """
    n = (name or "").strip().lower()
    if n in ("llama", "strata"):
        return "local"
    return n


def get_api_url() -> str:
    """Return the API URL for the currently selected provider.

    coolems_server picks its LLM engine from SERVER_BACKEND (normalized):
    "local" -> LLAMA_URL (the local registry owns routing over llama + strata; this URL is
    the disk-scan/OCR primary), "deepseek" -> DEEPSEEK_BASE_URL (hosted API, attach-only),
    "openai" -> OPENAI_BASE_URL (hosted API, attach-only), "dynamic" -> LLAMA_URL (the mixed
    registry owns real routing; this URL is only the local disk-scan/OCR primary)."""
    if PROVIDER in ("llama", "coolems_server"):
        backend = normalize_server_backend(SERVER_BACKEND)
        if backend == "deepseek":
            return DEEPSEEK_BASE_URL
        if backend == "openai":
            return OPENAI_BASE_URL
        if backend in ("local", "dynamic"):
            return LLAMA_URL
        return LLAMA_URL
    elif PROVIDER == "coolems_client":
        return ""  # Client connects via encrypted WebSocket, no local API URL needed
    raise ValueError(f"Unknown provider: {PROVIDER}")


def get_provider_name() -> str:
    """Return the currently selected provider name."""
    return PROVIDER


def set_server_backend(name: str) -> None:
    """Runtime override of the LLM engine ("local" | "deepseek" | "openai" | "dynamic").

    Legacy "llama"/"strata" are normalized to "local" (normalize_server_backend). code.py
    calls this when the CLI names the engine explicitly, which is more specific than
    config.SERVER_BACKEND. Both copies are updated: get_api_url() reads this module's global
    while app code reads config.SERVER_BACKEND from the package re-export.
    """
    global SERVER_BACKEND
    name = normalize_server_backend(name)
    SERVER_BACKEND = name
    try:
        import config as _pkg
        _pkg.SERVER_BACKEND = name
    except Exception:  # pragma: no cover - defensive
        pass


# ---------------------------------------------------------------------------
# Llama server instances - config/llama_servers.json (2026-09-08 multi-chat)
# ---------------------------------------------------------------------------

_logger = _logging.getLogger("COOLEMS.Config")


@_dataclass(frozen=True)
class LlamaServerInstance:
    """One llama-server instance to create/attach at boot.

    Fields: name, host, port - endpoint identity. concurrency - None means DISCOVER from
    /props.total_slots, an int is an upper bound. thinking - optional per-entry override of
    what this model's thinking controls are; discovery from the endpoint's chat template is
    the default, this pins the truth for an ambiguous or vendor-patched template, e.g.
      "thinking": {"efforts": ["low","medium","xhigh"], "default": "medium",
                   "toggle": true, "preserve": true, "hint": "unsloth patch"}
    or the shorthand "thinking": ["low","medium","xhigh"]. Unstated fields stay as
    discovered (app/providers/llama/thinking.py).
    """
    name: str
    host: str
    port: int
    concurrency: Optional[int] = None
    thinking: Optional[dict] = None

    @property
    def api_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def is_local(self) -> bool:
        """Loopback = the instance WE spawn. Everything else is attach-only."""
        return self.host.strip().lower() in ("127.0.0.1", "localhost", "::1")


def _parse_instance_concurrency(entry: dict, loopback: bool, index: int) -> Optional[int]:
    """Validate one llama_servers.json 'concurrency' (alias 'parallel') value.

    None on missing/bad input means "discover from /props.total_slots". A local instance with
    None is spawned with --parallel LLAMA_SERVER_PARALLEL, after which discovery takes over.
    An explicit int is an upper bound and the exact spawn value for a local instance.
    """
    raw = entry.get("concurrency", entry.get("parallel"))
    if raw is None:
        return None

    # bool is a subclass of int in Python - reject it explicitly.
    if isinstance(raw, bool) or not isinstance(raw, int):
        _logger.warning(
            "[CONFIG] llama_servers.json entry #%d has an invalid 'concurrency' (%r) - "
            "%s", index, raw,
            f"spawning with {LLAMA_SERVER_PARALLEL} slot(s), then discovering from /props"
            if loopback else "will discover it from /props",
        )
        return None

    if raw < 1:
        _logger.warning(
            "[CONFIG] llama_servers.json entry #%d has 'concurrency' < 1 (%r) - %s",
            index, raw,
            f"spawning with {LLAMA_SERVER_PARALLEL} slot(s), then discovering from /props"
            if loopback else "will discover it from /props",
        )
        return None

    if raw > LLAMA_MAX_CONCURRENCY:
        _logger.warning(
            "[CONFIG] llama_servers.json entry #%d 'concurrency' %d exceeds LLAMA_MAX_CONCURRENCY=%d - clamped",
            index, raw, LLAMA_MAX_CONCURRENCY,
        )
        return LLAMA_MAX_CONCURRENCY

    return raw


def _parse_instance_ctx_per_slot(entry: dict, source: str, index: int) -> Optional[int]:
    """Validate an optional ``ctx_per_slot`` override on a server instance entry.

     Only a fallback for an endpoint whose /props reports no n_ctx: a
    reported per-slot context always wins (backend_registry.refresh_props overwrites this).
    Bad input is said and ignored - it must never stop a boot.
    """
    raw = entry.get("ctx_per_slot")
    if raw is None:
        return None
    # bool is a subclass of int in Python - reject it explicitly.
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        _logger.warning(
            "[CONFIG] %s entry #%d has an invalid 'ctx_per_slot' (%r) - ignored "
            "(the per-slot context comes from /props)", source, index, raw
        )
        return None
    return raw


def _parse_thinking(entry: dict, source: str, index: int) -> Optional[dict]:
    """Validate an optional 'thinking' override on a server entry.

    Accepts the shorthand list ["low","medium","xhigh"] or an object
    {efforts, default, toggle, preserve, budget, enforced, emit_only, hint}. Bad input is
    logged and ignored, leaving thinking to chat-template discovery - a hand-edited file must
    never stop a boot.
    """
    raw = entry.get("thinking")
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        efforts = [str(e).strip().lower() for e in raw if str(e).strip()]
        return {"efforts": efforts} if efforts else None
    if not isinstance(raw, dict):
        _logger.warning("[CONFIG] %s entry #%d has an invalid 'thinking' (%r) - ignored "
                        "(expected a list of levels or an object)", source, index, raw)
        return None
    out: dict = {}
    efforts = raw.get("efforts", raw.get("values"))
    if isinstance(efforts, (list, tuple)):
        cleaned = [str(e).strip().lower() for e in efforts if str(e).strip()]
        if cleaned:
            out["efforts"] = cleaned
    elif efforts is not None:
        _logger.warning("[CONFIG] %s entry #%d 'thinking.efforts' is not a list (%r) - ignored",
                        source, index, efforts)
    for key in ("default", "hint"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip().lower() if key == "default" else val.strip()
    for key in ("toggle", "preserve", "budget", "enforced", "emit_only"):
        val = raw.get(key)
        if isinstance(val, bool):
            out[key] = val
    budgets = raw.get("budgets")
    if isinstance(budgets, dict):
        clean: dict = {}
        for k, v in budgets.items():
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                _logger.warning("[CONFIG] %s entry #%d 'thinking.budgets.%s' is not a "
                                "non-negative int (%r) - that level stays uncapped",
                                source, index, k, v)
                continue
            clean[str(k).strip().lower()] = v
        if clean:
            out["budgets"] = clean
    elif budgets is not None:
        _logger.warning("[CONFIG] %s entry #%d 'thinking.budgets' is not an object (%r) "
                        "- ignored (global LLAMA_THINKING_BUDGET applies)", source, index, budgets)
    return out or None


def _default_local_instance() -> "LlamaServerInstance":
    """The always-present local instance (single-server behaviour).

    concurrency=None: slots are discovered from /props after the spawn, which uses
    --parallel LLAMA_SERVER_PARALLEL as a launch fallback (see ensure_started()).
    """
    return LlamaServerInstance("local", "127.0.0.1", LLAMA_SERVER_PORT, None)


def _write_default_local_file(path: str) -> None:
    """Re-create a missing llama_servers.json with the
    default local entry. Best-effort - a write failure only costs one boot cycle.
    """
    try:
        payload = _json.dumps(
            [{"name": "local", "host": "127.0.0.1", "port": LLAMA_SERVER_PORT}],
            indent=2,
        ) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
    except OSError as e:
        _logger.error("[CONFIG] Could not re-create %s: %s", path, e)


def _local_servers_entries():
    """Entries of config/local_servers.json, or None when missing/empty/corrupt.

    None keeps the llama/strata loaders on their own legacy files (llama_servers.json /
    strata_servers.json), so a fresh checkout without local_servers.json behaves as before.
    """
    try:
        with open(LOCAL_SERVERS_FILE, "r", encoding="utf-8") as f:
            raw = _json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(raw, list) and raw:
        return raw
    return None


def get_llama_server_instances() -> list["LlamaServerInstance"]:
    """Fresh read + validation of config/llama_servers.json.

    The file is the single source of truth for WHICH llama servers we create and is re-read
    on every call (boot reads it once; tests may point LLAMA_SERVERS_FILE elsewhere).
    """
    local = _local_servers_entries()
    if local is not None:
        # (2026-12 local_servers) unified local endpoint list takes over when non-empty.
        path = LOCAL_SERVERS_FILE
        raw = local
    else:
        path = LLAMA_SERVERS_FILE
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = _json.load(f)
        except FileNotFoundError:
            # (2026-09-09 default-local fix) always keep a local entry in the list and
            # re-seed the missing file so it exists for hand-editing afterwards.
            _logger.warning(
                "[CONFIG] %s not found - recreating it with the default local instance 127.0.0.1:%d",
                path, LLAMA_SERVER_PORT,
            )
            _write_default_local_file(path)
            return [_default_local_instance()]
        except (OSError, ValueError) as e:
            _logger.warning(
                "[CONFIG] %s unreadable/invalid JSON (%s) - keeping the default local instance 127.0.0.1:%d "
                "(the corrupt file is left in place for inspection; fix it to configure more instances)",
                path, e, LLAMA_SERVER_PORT,
            )
            return [_default_local_instance()]

    if not isinstance(raw, list):
        _logger.warning(
            "[CONFIG] %s must be a JSON LIST of {name, host, port, concurrency} entries - using the default local instance 127.0.0.1:%d",
            path, LLAMA_SERVER_PORT,
        )
        return [_default_local_instance()]

    instances: list[LlamaServerInstance] = []
    seen: set[tuple[str, int]] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            _logger.warning("[CONFIG] llama_servers.json entry #%d is not an object - skipped", i)
            continue
        host = str(entry.get("host") or "").strip()
        port_raw = entry.get("port")
        name = str(entry.get("name") or "").strip()
        if not host:
            _logger.warning("[CONFIG] llama_servers.json entry #%d has no 'host' - skipped", i)
            continue
        # bool is a subclass of int in Python - reject it explicitly.
        if isinstance(port_raw, bool) or not isinstance(port_raw, int) or not (0 < port_raw < 65536):
            _logger.warning(
                "[CONFIG] llama_servers.json entry #%d has an invalid 'port' (%r) - skipped", i, port_raw
            )
            continue
        key = ("127.0.0.1" if host.lower() == "localhost" else host.lower(), port_raw)
        if key in seen:
            _logger.warning("[CONFIG] llama_servers.json duplicate host:port %s:%d - deduped", host, port_raw)
            continue
        seen.add(key)
        loopback = host.lower() in ("127.0.0.1", "localhost", "::1")
        concurrency = _parse_instance_concurrency(entry, loopback=loopback, index=i)
        instances.append(
            LlamaServerInstance(name or f"{host}:{port_raw}", host, port_raw, concurrency,
                                thinking=_parse_thinking(entry, "llama_servers.json", i))
        )

    if not instances:
        _logger.warning(
            "[CONFIG] %s has no valid entries - using the default local instance 127.0.0.1:%d "
            "(the file is kept; add a {name, host, port, concurrency} entry to configure more instances)",
            path, LLAMA_SERVER_PORT,
        )
        return [_default_local_instance()]

    return instances


# ---------------------------------------------------------------------------
# Strata instances - config/strata_servers.json (2026-11 strata backend)
# ---------------------------------------------------------------------------

# Path to the hand-editable Strata endpoint list. Same contract as llama_servers.json, but
# every entry is ATTACH-ONLY: Strata starts its own inference process, so the brain only
# probes and talks HTTP to it. Gitignored (per-machine, carries the Bearer key); the
# .example.json template is tracked and bootstrap.py seeds the real file at first boot.
STRATA_SERVERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "strata_servers.json")


@_dataclass(frozen=True)
class StrataServerInstance(LlamaServerInstance):
    """One endpoint to attach to at boot."""
    api_key: Optional[str] = None
    ctx_per_slot: Optional[int] = None

    @property
    def kind(self) -> str:
        return "strata"

    @property
    def is_spawnable(self) -> bool:
        """False always: owns its process, the brain only attaches."""
        return False


def strata_auth_headers(api_key: Optional[str]) -> Optional[dict]:
    """Bearer auth headers for a endpoint, or None when no key is configured."""
    key = (api_key or "").strip()
    if not key:
        return None
    return {"Authorization": f"Bearer {key}"}


def _default_strata_instance() -> "StrataServerInstance":
    """The always-present local endpoint (127.0.0.1:STRATA_SERVER_PORT)."""
    return StrataServerInstance("strata", "127.0.0.1", STRATA_SERVER_PORT,
                                concurrency=None, api_key=None)


def _write_default_strata_file(path: str) -> None:
    """Re-create a missing strata_servers.json with the default local entry. Best-effort."""
    try:
        payload = _json.dumps(
            [{"name": "strata", "host": "127.0.0.1", "port": STRATA_SERVER_PORT, "api_key": ""}],
            indent=2,
        ) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
    except OSError as e:
        _logger.error("[CONFIG] Could not re-create %s: %s", path, e)


def get_strata_server_instances() -> list["StrataServerInstance"]:
    """Fresh read + validation of config/strata_servers.json (mirror of the llama loader).

    Hand-edited file, so forgiving but loud: a non-object entry, missing host or bad port is
    skipped with a warning; duplicate host:port is deduped (first wins); a missing 'api_key'
    falls back to config.STRATA_API_KEY, then env STRATA_API_KEY; an empty or invalid list
    falls back to the default local endpoint, and a missing file is re-seeded with that
    entry. Returns a non-empty list of StrataServerInstance.
    """
    local = _local_servers_entries()
    env_key = (os.environ.get("STRATA_API_KEY") or "").strip()
    config_key = (STRATA_API_KEY or "").strip()

    if local is not None:
        # (2026-12 local_servers) unified local endpoint list takes over when non-empty.
        path = LOCAL_SERVERS_FILE
        raw = local
    else:
        path = STRATA_SERVERS_FILE
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = _json.load(f)
        except FileNotFoundError:
            _logger.warning(
                "[CONFIG] %s not found - recreating it with the default local endpoint 127.0.0.1:%d",
                path, STRATA_SERVER_PORT,
            )
            _write_default_strata_file(path)
            return [_default_strata_instance()]
        except (OSError, ValueError) as e:
            _logger.warning(
                "[CONFIG] %s unreadable/invalid JSON (%s) - keeping the default local endpoint 127.0.0.1:%d "
                "(the corrupt file is left in place for inspection; fix it to configure more endpoints)",
                path, e, STRATA_SERVER_PORT,
            )
            return [_default_strata_instance()]

    if not isinstance(raw, list):
        _logger.warning(
            "[CONFIG] %s must be a JSON LIST of {name, host, port, api_key, concurrency} entries "
            "- using the default local endpoint 127.0.0.1:%d",
            path, STRATA_SERVER_PORT,
        )
        return [_default_strata_instance()]

    instances: list[StrataServerInstance] = []
    seen: set[tuple[str, int]] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            _logger.warning("[CONFIG] strata_servers.json entry #%d is not an object - skipped", i)
            continue
        host = str(entry.get("host") or "").strip()
        port_raw = entry.get("port")
        name = str(entry.get("name") or "").strip()
        if not host:
            _logger.warning("[CONFIG] strata_servers.json entry #%d has no 'host' - skipped", i)
            continue
        # bool is a subclass of int in Python - reject it explicitly.
        if isinstance(port_raw, bool) or not isinstance(port_raw, int) or not (0 < port_raw < 65536):
            _logger.warning(
                "[CONFIG] strata_servers.json entry #%d has an invalid 'port' (%r) - skipped", i, port_raw
            )
            continue
        key = ("127.0.0.1" if host.lower() == "localhost" else host.lower(), port_raw)
        if key in seen:
            _logger.warning("[CONFIG] strata_servers.json duplicate host:port %s:%d - deduped", host, port_raw)
            continue
        seen.add(key)
        loopback = host.lower() in ("127.0.0.1", "localhost", "::1")
        concurrency = _parse_instance_concurrency(entry, loopback=loopback, index=i)
        api_key = str(entry.get("api_key") or "").strip() or config_key or env_key or None
        ctx_per_slot = _parse_instance_ctx_per_slot(entry, "strata_servers.json", i)
        instances.append(
            StrataServerInstance(name or f"{host}:{port_raw}", host, port_raw,
                                 concurrency,
                                 thinking=_parse_thinking(entry, "strata_servers.json", i),
                                 api_key=api_key, ctx_per_slot=ctx_per_slot)
        )

    if not instances:
        _logger.warning(
            "[CONFIG] strata_servers.json has no valid entries - using the default local endpoint 127.0.0.1:%d "
            "(the file is kept; add a {name, host, port, api_key, concurrency} entry to configure more endpoints)",
            STRATA_SERVER_PORT,
        )
        return [_default_strata_instance()]

    return instances


# ---------------------------------------------------------------------------
# Basalt endpoints - <providers>/<name>/provider.json (type = "basalt")
# ---------------------------------------------------------------------------

BASALT_PROVIDER_TYPE = "basalt"


@_dataclass(frozen=True)
class BasaltServerInstance(LlamaServerInstance):
    """One local Basalt endpoint (basalt serve) the registry attaches to at boot.

    Basalt owns its own process (the provider supervisor / Providers tab starts and keeps
    it alive), so the registry only probes /health + /props and routes chat to it - it is
    always attach-only.
    """
    api_key: Optional[str] = None
    ctx_per_slot: Optional[int] = None

    @property
    def kind(self) -> str:
        return "basalt"

    @property
    def is_spawnable(self) -> bool:
        """False always: the provider supervisor owns the basalt process."""
        return False


def _providers_dir_path() -> str:
    """Providers folder: config/provider_dir.json providers_dir, else <SERVER>/providers."""
    cfg_dir = os.path.dirname(os.path.abspath(__file__))
    raw = ""
    try:
        with open(os.path.join(cfg_dir, "provider_dir.json"), "r", encoding="utf-8") as f:
            data = _json.load(f)
        if isinstance(data, dict):
            raw = str(data.get("providers_dir") or "").strip()
    except (OSError, ValueError):
        raw = ""
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.join(os.path.dirname(cfg_dir), "providers")


def get_basalt_server_instances() -> list["BasaltServerInstance"]:
    """Basalt endpoints from the provider configs (<providers>/<name>/provider.json).

    Each provider config with "type": "basalt" and "enabled": true is one endpoint; its
    server.host / server.port is the address the registry probes. A matching entry in
    config/local_servers.json (same host:port) supplies optional tuning - concurrency,
    ctx_per_slot, api_key, thinking. Returns [] when there is no basalt provider config.
    """
    providers = _providers_dir_path()
    try:
        names = sorted(os.listdir(providers), key=str.lower)
    except OSError:
        return []

    tune_by_key: dict[tuple, dict] = {}
    for entry in (_local_servers_entries() or []):
        if not isinstance(entry, dict):
            continue
        try:
            port = int(entry.get("port"))
        except (TypeError, ValueError):
            continue
        host = str(entry.get("host") or "").strip().lower()
        if host and 0 < port < 65536:
            tune_by_key.setdefault(("127.0.0.1" if host == "localhost" else host, port), entry)

    instances: list[BasaltServerInstance] = []
    seen: set[tuple] = set()
    for i, name in enumerate(names):
        folder = os.path.join(providers, name)
        if name.startswith(".") or not os.path.isdir(folder):
            continue
        try:
            with open(os.path.join(folder, "provider.json"), "r", encoding="utf-8") as f:
                cfg = _json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(cfg, dict):
            continue
        if str(cfg.get("type") or "").strip().lower() != BASALT_PROVIDER_TYPE:
            continue
        if cfg.get("enabled") is False:
            continue
        server = cfg.get("server") if isinstance(cfg.get("server"), dict) else {}
        host = str(server.get("host") or "127.0.0.1").strip() or "127.0.0.1"
        port_raw = server.get("port")
        if isinstance(port_raw, bool) or not isinstance(port_raw, int) or not (0 < port_raw < 65536):
            _logger.warning("[CONFIG] basalt provider '%s' has an invalid server.port (%r) - skipped",
                            name, port_raw)
            continue
        key = ("127.0.0.1" if host.lower() == "localhost" else host.lower(), port_raw)
        if key in seen:
            continue
        seen.add(key)
        tune = tune_by_key.get(key) or {}
        loopback = key[0] == "127.0.0.1"
        concurrency = _parse_instance_concurrency(tune, loopback=loopback, index=i)
        ctx_per_slot = _parse_instance_ctx_per_slot(tune, "local_servers.json", i)
        api_key = (str(tune.get("api_key") or "").strip()
                   or str(cfg.get("api_key") or "").strip() or None)
        instances.append(BasaltServerInstance(
            str(cfg.get("name") or name).strip() or name, host, port_raw, concurrency,
            thinking=_parse_thinking(tune, f"provider '{name}'", i),
            api_key=api_key, ctx_per_slot=ctx_per_slot))
    return instances


# ---------------------------------------------------------------------------
# DeepSeek endpoints - config/deepseek_servers.json (2026-11 deepseek backend)
# ---------------------------------------------------------------------------

# Path to the hand-editable DeepSeek endpoint list. Same contract as strata_servers.json,
# but the host is a hosted API (https://api.deepseek.com), so an entry carries a base_url
# instead of host/port. Every entry is ATTACH-ONLY: no process, no model loading. Gitignored
# (per-machine, carries the Bearer key); the .example.json template is tracked and
# bootstrap.py seeds the real file at first boot.
DEEPSEEK_SERVERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deepseek_servers.json")


@_dataclass(frozen=True)
class DeepSeekServerInstance(LlamaServerInstance):
    """One hosted DeepSeek endpoint to attach to at boot.

    base_url is the endpoint identity (host/port are derived from it so the inherited
    api_url property still works). ctx_per_slot is the per-model context window used when
    /models reports none. concurrency is the fan-out cap for this endpoint (DeepSeek has no
    /props.total_slots); None means the registry default of one slot per model.
    """
    api_key: Optional[str] = None
    ctx_per_slot: Optional[int] = None
    base_url: Optional[str] = None
    # Set by the registry when one endpoint is expanded into one routable backend per
    # served model id (see LlmBackendRegistry). Empty on the endpoint-level entry.
    model_id: Optional[str] = None

    @property
    def kind(self) -> str:
        return "deepseek"

    @property
    def is_spawnable(self) -> bool:
        """False always: a hosted API, the brain only attaches."""
        return False

    @property
    def api_url(self) -> str:
        return (self.base_url or f"http://{self.host}:{self.port}").rstrip("/")

    @property
    def is_local(self) -> bool:
        """A hosted API is never loopback, even when pointed at localhost in tests."""
        return False


def deepseek_auth_headers(api_key: Optional[str]) -> Optional[dict]:
    """Bearer auth headers for a DeepSeek endpoint, or None when no key is configured."""
    key = (api_key or "").strip()
    if not key:
        return None
    return {"Authorization": f"Bearer {key}"}


def _default_deepseek_instance() -> "DeepSeekServerInstance":
    """The always-present endpoint (DEEPSEEK_BASE_URL)."""
    parsed = urlparse(DEEPSEEK_BASE_URL)
    return DeepSeekServerInstance(
        "deepseek", parsed.hostname or "api.deepseek.com",
        parsed.port or (443 if parsed.scheme == "https" else 80),
        concurrency=None, api_key=None, base_url=DEEPSEEK_BASE_URL,
    )


def _write_default_deepseek_file(path: str) -> None:
    """Re-create a missing deepseek_servers.json with the default entry. Best-effort."""
    try:
        payload = _json.dumps(
            [{"name": "deepseek", "base_url": DEEPSEEK_BASE_URL, "api_key": ""}],
            indent=2,
        ) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
    except OSError as e:
        _logger.error("[CONFIG] Could not re-create %s: %s", path, e)


def get_deepseek_server_instances() -> list["DeepSeekServerInstance"]:
    """Fresh read + validation of config/deepseek_servers.json (mirror of the strata loader).

    Hand-edited file, so forgiving but loud: a non-object entry or a base_url that is not an
    http(s) URL is skipped with a warning; duplicate base_url is deduped (first wins); a
    missing 'api_key' falls back to config.DEEPSEEK_API_KEY, then env DEEPSEEK_API_KEY; an
    empty or invalid list falls back to the default endpoint, and a missing file is re-seeded
    with that entry. Returns a non-empty list of DeepSeekServerInstance.
    """
    path = DEEPSEEK_SERVERS_FILE
    env_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    config_key = (DEEPSEEK_API_KEY or "").strip()

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = _json.load(f)
    except FileNotFoundError:
        _logger.warning(
            "[CONFIG] %s not found - recreating it with the default endpoint %s",
            path, DEEPSEEK_BASE_URL,
        )
        _write_default_deepseek_file(path)
        return [_default_deepseek_instance()]
    except (OSError, ValueError) as e:
        _logger.warning(
            "[CONFIG] %s unreadable/invalid JSON (%s) - keeping the default endpoint %s "
            "(the corrupt file is left in place for inspection; fix it to configure more endpoints)",
            path, e, DEEPSEEK_BASE_URL,
        )
        return [_default_deepseek_instance()]

    if not isinstance(raw, list):
        _logger.warning(
            "[CONFIG] %s must be a JSON LIST of {name, base_url, api_key, concurrency} entries "
            "- using the default endpoint %s", path, DEEPSEEK_BASE_URL,
        )
        return [_default_deepseek_instance()]

    instances: list[DeepSeekServerInstance] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            _logger.warning("[CONFIG] deepseek_servers.json entry #%d is not an object - skipped", i)
            continue
        base = str(entry.get("base_url") or entry.get("url") or "").strip().rstrip("/")
        name = str(entry.get("name") or "").strip()
        if not base or urlparse(base).scheme not in ("http", "https") or not urlparse(base).hostname:
            _logger.warning(
                "[CONFIG] deepseek_servers.json entry #%d has an invalid 'base_url' (%r) - skipped "
                "(expected e.g. %s)", i, base, DEEPSEEK_BASE_URL,
            )
            continue
        if base.lower() in seen:
            _logger.warning("[CONFIG] deepseek_servers.json duplicate base_url %s - deduped", base)
            continue
        seen.add(base.lower())
        parsed = urlparse(base)
        concurrency = _parse_instance_concurrency(entry, loopback=False, index=i)
        api_key = str(entry.get("api_key") or "").strip() or config_key or env_key or None
        ctx_per_slot = _parse_instance_ctx_per_slot(entry, "deepseek_servers.json", i)
        instances.append(
            DeepSeekServerInstance(name or parsed.hostname, parsed.hostname,
                                  parsed.port or (443 if parsed.scheme == "https" else 80),
                                  concurrency,
                                  thinking=_parse_thinking(entry, "deepseek_servers.json", i),
                                  api_key=api_key, ctx_per_slot=ctx_per_slot, base_url=base)
        )

    if not instances:
        _logger.warning(
            "[CONFIG] deepseek_servers.json has no valid entries - using the default endpoint %s "
            "(the file is kept; add a {name, base_url, api_key, concurrency} entry to configure more endpoints)",
            DEEPSEEK_BASE_URL,
        )
        return [_default_deepseek_instance()]

    return instances
# ---------------------------------------------------------------------------
# OpenAI endpoints - config/openai_servers.json (2026-11 openai backend)
# ---------------------------------------------------------------------------

# Path to the hand-editable OpenAI endpoint list. Same contract as deepseek_servers.json:
# the host is a hosted API (https://api.openai.com/v1), so an entry carries a base_url
# instead of host/port. Every entry is ATTACH-ONLY: no process, no model loading.
# Gitignored (per-machine, carries the Bearer key); the .example.json template is tracked
# and bootstrap.py seeds the real file at first boot.
OPENAI_SERVERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "openai_servers.json")


@_dataclass(frozen=True)
class OpenAIServerInstance(LlamaServerInstance):
    """One hosted OpenAI endpoint to attach to at boot.

    base_url is the endpoint identity (host/port are derived from it so the inherited
    api_url property still works). ctx_per_slot is the per-model context window used when
    the static metadata table reports none. concurrency is the fan-out cap for this
    endpoint; None means the registry default of one slot per model.
    """
    api_key: Optional[str] = None
    ctx_per_slot: Optional[int] = None
    base_url: Optional[str] = None
    # Set by the registry when one endpoint is expanded into one routable backend per
    # served model id (see LlmBackendRegistry). Empty on the endpoint-level entry.
    model_id: Optional[str] = None
    @property
    def kind(self) -> str:
        return "openai"

    @property
    def is_spawnable(self) -> bool:
        """False always: a hosted API, the brain only attaches."""
        return False

    @property
    def api_url(self) -> str:
        return (self.base_url or f"http://{self.host}:{self.port}").rstrip("/")

    @property
    def is_local(self) -> bool:
        """A hosted API is never loopback, even when pointed at localhost in tests."""
        return False


def openai_auth_headers(api_key: Optional[str]) -> Optional[dict]:
    """Bearer auth headers for an OpenAI endpoint, or None when no key is configured."""
    key = (api_key or "").strip()
    if not key:
        return None
    return {"Authorization": f"Bearer {key}"}


def _default_openai_instance() -> "OpenAIServerInstance":
    """The always-present endpoint (OPENAI_BASE_URL)."""
    parsed = urlparse(OPENAI_BASE_URL)
    return OpenAIServerInstance(
        "openai", parsed.hostname or "api.openai.com",
        parsed.port or (443 if parsed.scheme == "https" else 80),
        concurrency=None, api_key=None, base_url=OPENAI_BASE_URL,
    )


def _write_default_openai_file(path: str) -> None:
    """Re-create a missing openai_servers.json with the default entry. Best-effort."""
    try:
        payload = _json.dumps(
            [{"name": "openai", "base_url": OPENAI_BASE_URL, "api_key": ""}],
            indent=2,
        ) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
    except OSError as e:
        _logger.error("[CONFIG] Could not re-create %s: %s", path, e)


def get_openai_server_instances() -> list["OpenAIServerInstance"]:
    """Fresh read + validation of config/openai_servers.json (mirror of the deepseek loader).

    Hand-edited file, so forgiving but loud: a non-object entry or a base_url that is not an
    http(s) URL is skipped with a warning; duplicate base_url is deduped (first wins); a
    missing 'api_key' falls back to config.OPENAI_API_KEY, then env OPENAI_API_KEY; an
    empty or invalid list falls back to the default endpoint, and a missing file is re-seeded
    with that entry. Returns a non-empty list of OpenAIServerInstance.
    """
    path = OPENAI_SERVERS_FILE
    env_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    config_key = (OPENAI_API_KEY or "").strip()

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = _json.load(f)
    except FileNotFoundError:
        _logger.warning(
            "[CONFIG] %s not found - recreating it with the default endpoint %s",
            path, OPENAI_BASE_URL,
        )
        _write_default_openai_file(path)
        return [_default_openai_instance()]
    except (OSError, ValueError) as e:
        _logger.warning(
            "[CONFIG] %s unreadable/invalid JSON (%s) - keeping the default endpoint %s "
            "(the corrupt file is left in place for inspection; fix it to configure more endpoints)",
            path, e, OPENAI_BASE_URL,
        )
        return [_default_openai_instance()]

    if not isinstance(raw, list):
        _logger.warning(
            "[CONFIG] %s must be a JSON LIST of {name, base_url, api_key, concurrency} entries "
            "- using the default endpoint %s", path, OPENAI_BASE_URL,
        )
        return [_default_openai_instance()]

    instances: list[OpenAIServerInstance] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            _logger.warning("[CONFIG] openai_servers.json entry #%d is not an object - skipped", i)
            continue
        base = str(entry.get("base_url") or entry.get("url") or "").strip().rstrip("/")
        name = str(entry.get("name") or "").strip()
        if not base or urlparse(base).scheme not in ("http", "https") or not urlparse(base).hostname:
            _logger.warning(
                "[CONFIG] openai_servers.json entry #%d has an invalid 'base_url' (%r) - skipped "
                "(expected e.g. %s)", i, base, OPENAI_BASE_URL,
            )
            continue
        if base.lower() in seen:
            _logger.warning("[CONFIG] openai_servers.json duplicate base_url %s - deduped", base)
            continue
        seen.add(base.lower())
        parsed = urlparse(base)
        concurrency = _parse_instance_concurrency(entry, loopback=False, index=i)
        api_key = str(entry.get("api_key") or "").strip() or config_key or env_key or None
        ctx_per_slot = _parse_instance_ctx_per_slot(entry, "openai_servers.json", i)
        instances.append(
            OpenAIServerInstance(name or parsed.hostname, parsed.hostname,
                                 parsed.port or (443 if parsed.scheme == "https" else 80),
                                 concurrency,
                                 thinking=_parse_thinking(entry, "openai_servers.json", i),
                                 api_key=api_key, ctx_per_slot=ctx_per_slot, base_url=base)
        )

    if not instances:
        _logger.warning(
            "[CONFIG] openai_servers.json has no valid entries - using the default endpoint %s "
            "(the file is kept; add a {name, base_url, api_key, concurrency} entry to configure more endpoints)",
            OPENAI_BASE_URL,
        )
        return [_default_openai_instance()]

    return instances