"""Internal sub-package of client_config: settings-persistence code split out of config.py.

Modules:
  base       - settings.json load/save primitives (the single store every other module uses)
  engines    - search_engines.json persistence (which web search engines are enabled)
  connection - SERVER address resolution + known-good server memory (sticky failover)
  runtime    - Runtime-tab behavior settings (consent auto-approve, image-gen, card tint)

Public names are re-exported by client_config/config.py; import them from there.
"""

from ._base import SETTINGS_FILE, load_settings, save_settings
from .engines import (
    SEARCH_ENGINES_FILE,
    load_search_engines,
    save_search_engines,
    validate_engine_entry,
)
from .connection import (
    DEFAULT_PORT,
    get_good_server,
    get_local_lan_ip,
    get_server_address_list,
    normalize_server_addresses,
    remember_good_server,
    resolve_client_server_address,
)
from .runtime import (
    CONSENT_AUTO_APPROVE_DEFAULT,
    CONSENT_AUTO_APPROVE_SECONDS_DEFAULT,
    CONSENT_KINDS,
    CONSENT_NEVER_AUTO_KINDS,
    CONSENT_SETTING_KEYS,
    IMAGE_GEN_HEIGHT_DEFAULT,
    IMAGE_GEN_SIZE_MAX,
    IMAGE_GEN_SIZE_MIN,
    IMAGE_GEN_TIER_DEFAULT,
    IMAGE_GEN_TIERS,
    IMAGE_GEN_WIDTH_DEFAULT,
    PYTHON_EXEC_AUTO_APPROVE_DEFAULT,
    PYTHON_EXEC_AUTO_APPROVE_SECONDS_DEFAULT,
    QUESTION_DIALOG_COLOR_DEFAULT,
    QUESTION_DIALOG_HEX_LEN,
    coerce_image_gen_size,
    coerce_question_dialog_color,
    get_runtime_settings,
    is_question_dialog_color,
)

__all__ = [
    "SETTINGS_FILE", "load_settings", "save_settings",
    "SEARCH_ENGINES_FILE", "load_search_engines", "save_search_engines", "validate_engine_entry",
    "DEFAULT_PORT", "get_good_server", "get_local_lan_ip", "get_server_address_list",
    "normalize_server_addresses", "remember_good_server", "resolve_client_server_address",
    "CONSENT_AUTO_APPROVE_DEFAULT", "CONSENT_AUTO_APPROVE_SECONDS_DEFAULT", "CONSENT_KINDS",
    "CONSENT_NEVER_AUTO_KINDS", "CONSENT_SETTING_KEYS",
    "IMAGE_GEN_HEIGHT_DEFAULT", "IMAGE_GEN_SIZE_MAX", "IMAGE_GEN_SIZE_MIN",
    "IMAGE_GEN_TIER_DEFAULT", "IMAGE_GEN_TIERS", "IMAGE_GEN_WIDTH_DEFAULT",
    "PYTHON_EXEC_AUTO_APPROVE_DEFAULT", "PYTHON_EXEC_AUTO_APPROVE_SECONDS_DEFAULT",
    "QUESTION_DIALOG_COLOR_DEFAULT", "QUESTION_DIALOG_HEX_LEN",
    "coerce_image_gen_size", "coerce_question_dialog_color", "get_runtime_settings",
    "is_question_dialog_color",
]