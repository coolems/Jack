"""OpenAI backend constants + loader binding (SERVER_BACKEND = "openai").

OpenAI is a HOSTED OpenAI-compatible API (https://api.openai.com/v1). Same attach-only
contract as DeepSeek; models come from GET /v1/models and are the routing keys. Per-model
context/vision/effort metadata lives in app/providers/openai/models.py.
"""

import os as _os
from dataclasses import dataclass
from typing import Optional

from .hosted import HostedApiServerInstance, get_hosted_server_instances, hosted_auth_headers

OPENAI_SERVERS_FILE = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                                    "openai_servers.json")

# OpenAI API base URL (includes /v1, no trailing slash).
OPENAI_BASE_URL_CONST = "https://api.openai.com/v1"


@dataclass(frozen=True)
class OpenAIServerInstance(HostedApiServerInstance):
    """One hosted OpenAI endpoint to attach to at boot."""
    _kind_name = "openai"


def openai_auth_headers(api_key: Optional[str]) -> Optional[dict]:
    """Bearer auth headers for an OpenAI endpoint, or None when no key is configured."""
    return hosted_auth_headers(api_key)


def get_openai_server_instances(config_api_key: str, parallel: int, max_concurrency: int,
                                path: Optional[str] = None) -> list[OpenAIServerInstance]:
    """Fresh read + validation of config/openai_servers.json.

    A missing 'api_key' falls back to config.OPENAI_API_KEY (config_api_key), then env
    OPENAI_API_KEY. Returns a non-empty list of OpenAIServerInstance.
    """
    return get_hosted_server_instances(
        file_path=OPENAI_SERVERS_FILE, env_var="OPENAI_API_KEY",
        config_api_key=config_api_key, base_url_const=OPENAI_BASE_URL_CONST,
        default_name="openai", fallback_host="api.openai.com",
        parallel=parallel, max_concurrency=max_concurrency,
        instance_cls=OpenAIServerInstance, path=path,
    )