"""Loader for config/strata_servers.json - attach-only Strata endpoints.

Strata runs its own inference process; the brain only probes and talks HTTP to it. Same
forgiving-but-loud contract as the llama loader: bad entries are skipped with warnings,
duplicates deduped, missing file re-seeded, empty result falls back to the default endpoint.
"""

import json
import os
from dataclasses import dataclass
from typing import Optional

from . import base
from .base import (LlamaServerInstance, bearer_headers, parse_instance_concurrency,
                   parse_instance_ctx_per_slot, parse_thinking)

STRATA_SERVERS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "strata_servers.json")


@dataclass(frozen=True)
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
    """Bearer auth headers for an endpoint, or None when no key is configured."""
    return bearer_headers(api_key)


def _default_strata_instance(port: int) -> StrataServerInstance:
    """The always-present local endpoint (127.0.0.1:<port>)."""
    return StrataServerInstance("strata", "127.0.0.1", port, concurrency=None, api_key=None)


def _write_default_strata_file(path: str, port: int) -> None:
    """Re-create a missing strata_servers.json with the default local entry. Best-effort."""
    try:
        payload = json.dumps(
            [{"name": "strata", "host": "127.0.0.1", "port": port, "api_key": ""}], indent=2,
        ) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
    except OSError as e:
        base.logger.error("[CONFIG] Could not re-create %s: %s", path, e)


def get_strata_server_instances(port: int, config_api_key: str, parallel: int,
                                max_concurrency: int, path: Optional[str] = None
                                ) -> list[StrataServerInstance]:
    """Fresh read + validation of config/strata_servers.json (mirror of the llama loader).

    A missing 'api_key' falls back to config.STRATA_API_KEY (config_api_key), then env
    STRATA_API_KEY. Returns a non-empty list of StrataServerInstance.
    """
    from . import base

    path = path or STRATA_SERVERS_FILE
    env_key = (os.environ.get("STRATA_API_KEY") or "").strip()
    config_key = (config_api_key or "").strip()

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        base.logger.warning(
            "[CONFIG] %s not found - recreating it with the default local endpoint 127.0.0.1:%d",
            path, port,
        )
        _write_default_strata_file(path, port)
        return [_default_strata_instance(port)]
    except (OSError, ValueError) as e:
        base.logger.warning(
            "[CONFIG] %s unreadable/invalid JSON (%s) - keeping the default local endpoint 127.0.0.1:%d "
            "(the corrupt file is left in place for inspection; fix it to configure more endpoints)",
            path, e, port,
        )
        return [_default_strata_instance(port)]

    if not isinstance(raw, list):
        base.logger.warning(
            "[CONFIG] %s must be a JSON LIST of {name, host, port, api_key, concurrency} entries "
            "- using the default local endpoint 127.0.0.1:%d",
            path, port,
        )
        return [_default_strata_instance(port)]

    instances: list[StrataServerInstance] = []
    seen: set[tuple[str, int]] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            base.logger.warning("[CONFIG] strata_servers.json entry #%d is not an object - skipped", i)
            continue
        host = str(entry.get("host") or "").strip()
        port_raw = entry.get("port")
        name = str(entry.get("name") or "").strip()
        if not host:
            base.logger.warning("[CONFIG] strata_servers.json entry #%d has no 'host' - skipped", i)
            continue
        # bool is a subclass of int in Python - reject it explicitly.
        if isinstance(port_raw, bool) or not isinstance(port_raw, int) or not (0 < port_raw < 65536):
            base.logger.warning(
                "[CONFIG] strata_servers.json entry #%d has an invalid 'port' (%r) - skipped", i, port_raw
            )
            continue
        key = ("127.0.0.1" if host.lower() == "localhost" else host.lower(), port_raw)
        if key in seen:
            base.logger.warning("[CONFIG] strata_servers.json duplicate host:port %s:%d - deduped", host, port_raw)
            continue
        seen.add(key)
        loopback = host.lower() in ("127.0.0.1", "localhost", "::1")
        concurrency = parse_instance_concurrency(entry, loopback=loopback, index=i,
                                                 default_parallel=parallel, max_concurrency=max_concurrency)
        api_key = str(entry.get("api_key") or "").strip() or config_key or env_key or None
        ctx_per_slot = parse_instance_ctx_per_slot(entry, "strata_servers.json", i)
        instances.append(
            StrataServerInstance(name or f"{host}:{port_raw}", host, port_raw,
                                 concurrency,
                                 thinking=parse_thinking(entry, "strata_servers.json", i),
                                 api_key=api_key, ctx_per_slot=ctx_per_slot)
        )

    if not instances:
        base.logger.warning(
            "[CONFIG] strata_servers.json has no valid entries - using the default local endpoint 127.0.0.1:%d "
            "(the file is kept; add a {name, host, port, api_key, concurrency} entry to configure more endpoints)",
            port,
        )
        return [_default_strata_instance(port)]

    return instances