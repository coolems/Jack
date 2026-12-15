"""Config constants injected into CLIENT-side tool code (one source of truth).

Tools run from sources compiled by the loader; the loader injects these values into the
exec globals as ``CONFIG_CONSTANTS`` and rewrites ``from config import X`` lines into real
assignments, so ``_const('WEB_SEARCH_...', default)`` / ``_cfg('FILE_EXEC_TIMEOUT', ...)``
in tool code resolve to the values below without any config module shipped over the wire.

Values already defined in ``client_config.config`` are read from there (single source).
The rest are CLIENT tool settings that only tool code consumes.
"""

#: Tool settings that live only here (values used by CLIENT-side tools).
EXTRA_TOOL_CONSTANTS = {
    # Web search
    "WEB_SEARCH_DEFAULT_MAX_RESULTS": 20,
    "WEB_SEARCH_DDGS_DEFAULT_RESULTS": 5,
    "WEB_SEARCH_WIKIPEDIA_TIMEOUT": 15,
    "WEB_SEARCH_DDGS_TIMEOUT": 20,
    "WEB_SEARCH_BING_TIMEOUT": 15,
    "WEB_SEARCH_SEARXNG_TIMEOUT": 15,
    "WEB_SEARCH_RESULT_SNIPPET_CHARS": 200,
    "WEB_SEARCH_OVERALL_DEADLINE_SEC": 12,
    "WEB_SEARCH_OUTPUT_MAX_CHARS": 8000,
    "WEB_SEARCH_SEARXNG_INSTANCES": [
        "https://searx.be",
        "https://search.bus-hit.me",
        "https://search.rowie.at",
        "https://searx.fmac.xyz",
        "https://searx.privacydev.net",
        "https://searx.tiegeek.fr",
    ],
    # Vision tools
    "OCR_TIMEOUT": 120,
    # Image generation tier pin ('auto'|'high'|'mid'|'low')
    "IMAGE_GEN_TIER_OVERRIDE": "low",
    # Browser automation
    "CHROME_CDP_PORT": 9222,
}

#: Names read from ``client_config.config`` (already defined there).
_CONFIG_BACKED_CONSTANTS = (
    "MODEL_NAME",
    "FILE_EXEC_OUTPUT_TRUNCATE_CHARS",
    "FILE_EXEC_ERROR_TRUNCATE_CHARS",
    "FILE_EXEC_TIMEOUT",
    "FILE_EXEC_MAX_TIMEOUT",
    "PYEXEC_ABORT_RESULT_PREFIX",
    "IMAGE_SUBPROCESS_TIMEOUT",
    "IMAGE_SUBPROCESS_TIMEOUT_OFFLOAD",
    "TOOLS_BOOTSTRAP_TIMEOUT_SEC",
)


def get_tool_config_constants() -> dict:
    """The full constants dict the loader injects into tool exec globals."""
    import client_config.config as cfg

    constants = dict(EXTRA_TOOL_CONSTANTS)
    for name in _CONFIG_BACKED_CONSTANTS:
        constants[name] = getattr(cfg, name)
    return constants
