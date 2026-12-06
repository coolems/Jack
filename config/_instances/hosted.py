"""Loader for hosted-API server lists (deepseek / openai).

Both contracts are identical: hand-editable JSON list where each entry carries a base_url
instead of host/port, ATTACH-ONLY (no process, no model loading), Bearer-key per request.
One generic loader serves both; deepseek.py / openai.py bind it with their own constants.
"""

import json
import os
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

from . import base
from .base import (LlamaServerInstance, bearer_headers, parse_instance_concurrency,
                   parse_instance_ctx_per_slot, parse_thinking)


@dataclass(frozen=True)
class HostedApiServerInstance(LlamaServerInstance):
    """One hosted OpenAI-compatible endpoint to attach to at boot.

    base_url is the endpoint identity (host/port are derived from it so the inherited
    api_url property still works). ctx_per_slot is the per-model context window used when the
    backend reports none. concurrency is the fan-out cap; None means the registry default of
    one slot per model. model_id is set by the registry when one endpoint is expanded into
    one routable backend per served model id.
    """
    api_key: Optional[str] = None
    ctx_per_slot: Optional[int] = None
    base_url: Optional[str] = None
    model_id: Optional[str] = None

    @property
    def kind(self) -> str:
        return getattr(type(self), "_kind_name", "hosted")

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


def _default_hosted_instance(base_url: str, name: str, fallback_host: str, cls):
    parsed = urlparse(base_url)
    return cls(
        name, parsed.hostname or fallback_host,
        parsed.port or (443 if parsed.scheme == "https" else 80),
        concurrency=None, api_key=None, base_url=base_url,
    )


def _write_default_hosted_file(path: str, base_url: str, name: str) -> None:
    """Re-create a missing servers.json with the default entry. Best-effort."""
    try:
        payload = json.dumps(
            [{"name": name, "base_url": base_url, "api_key": ""}], indent=2,
        ) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
    except OSError as e:
        base.logger.error("[CONFIG] Could not re-create %s: %s", path, e)


def get_hosted_server_instances(*, file_path: str, env_var: str, config_api_key: str,
                                base_url_const: str, default_name: str, fallback_host: str,
                                parallel: int, max_concurrency: int, instance_cls,
                                path: Optional[str] = None) -> list:
    """Fresh read + validation of a hosted-API servers.json (deepseek / openai contract).

    Forgiving but loud: an entry that is not an object or whose base_url is not an http(s) URL
    is skipped with a warning; duplicate base_url is deduped (first wins); a missing 'api_key'
    falls back to config_api_key then env <env_var>; an empty/invalid list falls back to the
    default endpoint and a missing file is re-seeded with it. Returns a non-empty list.
    """
    path = path or file_path
    env_key = (os.environ.get(env_var) or "").strip()
    config_key = (config_api_key or "").strip()

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        base.logger.warning(
            "[CONFIG] %s not found - recreating it with the default endpoint %s", path, base_url_const,
        )
        _write_default_hosted_file(path, base_url_const, default_name)
        return [_default_hosted_instance(base_url_const, default_name, fallback_host, instance_cls)]
    except (OSError, ValueError) as e:
        base.logger.warning(
            "[CONFIG] %s unreadable/invalid JSON (%s) - keeping the default endpoint %s "
            "(the corrupt file is left in place for inspection; fix it to configure more endpoints)",
            path, e, base_url_const,
        )
        return [_default_hosted_instance(base_url_const, default_name, fallback_host, instance_cls)]

    if not isinstance(raw, list):
        base.logger.warning(
            "[CONFIG] %s must be a JSON LIST of {name, base_url, api_key, concurrency} entries "
            "- using the default endpoint %s", path, base_url_const,
        )
        return [_default_hosted_instance(base_url_const, default_name, fallback_host, instance_cls)]

    instances: list = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            base.logger.warning("[CONFIG] %s entry #%d is not an object - skipped", os.path.basename(path), i)
            continue
        base_raw = str(entry.get("base_url") or entry.get("url") or "").strip().rstrip("/")
        name = str(entry.get("name") or "").strip()
        parsed_base = urlparse(base_raw)
        if not base_raw or parsed_base.scheme not in ("http", "https") or not parsed_base.hostname:
            base.logger.warning(
                "[CONFIG] %s entry #%d has an invalid 'base_url' (%r) - skipped (expected e.g. %s)",
                os.path.basename(path), i, base_raw, base_url_const,
            )
            continue
        if base_raw.lower() in seen:
            base.logger.warning("[CONFIG] %s duplicate base_url %s - deduped", os.path.basename(path), base_raw)
            continue
        seen.add(base_raw.lower())
        parsed = urlparse(base_raw)
        concurrency = parse_instance_concurrency(entry, loopback=False, index=i,
                                                 default_parallel=parallel, max_concurrency=max_concurrency)
        api_key = str(entry.get("api_key") or "").strip() or config_key or env_key or None
        ctx_per_slot = parse_instance_ctx_per_slot(entry, os.path.basename(path), i)
        instances.append(
            instance_cls(name or parsed.hostname, parsed.hostname,
                         parsed.port or (443 if parsed.scheme == "https" else 80),
                         concurrency,
                         thinking=parse_thinking(entry, os.path.basename(path), i),
                         api_key=api_key, ctx_per_slot=ctx_per_slot, base_url=base_raw)
        )

    if not instances:
        base.logger.warning(
            "[CONFIG] %s has no valid entries - using the default endpoint %s "
            "(the file is kept; add a {name, base_url, api_key, concurrency} entry to configure more endpoints)",
            os.path.basename(path), base_url_const,
        )
        return [_default_hosted_instance(base_url_const, default_name, fallback_host, instance_cls)]

    return instances


def hosted_auth_headers(api_key: Optional[str]) -> Optional[dict]:
    """Bearer auth headers for a hosted endpoint, or None when no key is configured."""
    return bearer_headers(api_key)