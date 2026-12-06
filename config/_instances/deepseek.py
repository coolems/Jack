"""DeepSeek backend constants + loader binding (SERVER_BACKEND = "deepseek").

DeepSeek is a HOSTED OpenAI-compatible API (https://api.deepseek.com). Attach-only: every
request carries a Bearer key; request/response payloads are transformed by
app/providers/deepseek/. Models come from GET /models and are the routing keys.
"""

import os as _os
from dataclasses import dataclass
from typing import Optional

from .hosted import HostedApiServerInstance, get_hosted_server_instances, hosted_auth_headers

DEEPSEEK_SERVERS_FILE = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                                      "deepseek_servers.json")

# DeepSeek API base URL (no trailing slash).
DEEPSEEK_BASE_URL_CONST = "https://api.deepseek.com"


@dataclass(frozen=True)
class DeepSeekServerInstance(HostedApiServerInstance):
    """One hosted DeepSeek endpoint to attach to at boot."""
    _kind_name = "deepseek"


def deepseek_auth_headers(api_key: Optional[str]) -> Optional[dict]:
    """Bearer auth headers for a DeepSeek endpoint, or None when no key is configured."""
    return hosted_auth_headers(api_key)


def get_deepseek_server_instances(config_api_key: str, parallel: int, max_concurrency: int,
                                  path: Optional[str] = None) -> list[DeepSeekServerInstance]:
    """Fresh read + validation of config/deepseek_servers.json.

    A missing 'api_key' falls back to config.DEEPSEEK_API_KEY (config_api_key), then env
    DEEPSEEK_API_KEY. Returns a non-empty list of DeepSeekServerInstance.
    """
    return get_hosted_server_instances(
        file_path=DEEPSEEK_SERVERS_FILE, env_var="DEEPSEEK_API_KEY",
        config_api_key=config_api_key, base_url_const=DEEPSEEK_BASE_URL_CONST,
        default_name="deepseek", fallback_host="api.deepseek.com",
        parallel=parallel, max_concurrency=max_concurrency,
        instance_cls=DeepSeekServerInstance, path=path,
    )