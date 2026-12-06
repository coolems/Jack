"""Loader for config/llama_servers.json - the local llama-server instance list.

The file is the single source of truth for WHICH llama servers we create; it is re-read on
every call so hand edits take effect without a restart. Missing/corrupt files fall back to a
default local instance (and re-seed the missing file), never to a crash.
"""

import json
import os
from typing import Optional

from . import base
from .base import LlamaServerInstance, parse_instance_concurrency, parse_thinking

LLAMA_SERVERS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "llama_servers.json")


def _default_local_instance(port: int) -> LlamaServerInstance:
    """The always-present local instance (single-server behaviour).

    concurrency=None: slots are discovered from /props after the spawn, which uses
    --parallel LLAMA_SERVER_PARALLEL as a launch fallback.
    """
    return LlamaServerInstance("local", "127.0.0.1", port, None)


def _write_default_local_file(path: str, port: int) -> None:
    """Re-create a missing llama_servers.json with the default local entry. Best-effort."""
    try:
        payload = json.dumps(
            [{"name": "local", "host": "127.0.0.1", "port": port}], indent=2,
        ) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
    except OSError as e:
        base.logger.error("[CONFIG] Could not re-create %s: %s", path, e)


def get_llama_server_instances(port: int, parallel: int, max_concurrency: int,
                               path: Optional[str] = None) -> list[LlamaServerInstance]:
    """Fresh read + validation of config/llama_servers.json.

    port/parallel/max_concurrency come from config constants (passed in to keep this module
    free of circular imports); path overrides LLAMA_SERVERS_FILE (tests may point it elsewhere).
    Forgiving but loud: bad entries are skipped with warnings, duplicates deduped, and an
    empty/invalid result falls back to the default local instance.
    """
    path = path or LLAMA_SERVERS_FILE
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        base.logger.warning(
            "[CONFIG] %s not found - recreating it with the default local instance 127.0.0.1:%d",
            path, port,
        )
        _write_default_local_file(path, port)
        return [_default_local_instance(port)]
    except (OSError, ValueError) as e:
        base.logger.warning(
            "[CONFIG] %s unreadable/invalid JSON (%s) - keeping the default local instance 127.0.0.1:%d "
            "(the corrupt file is left in place for inspection; fix it to configure more instances)",
            path, e, port,
        )
        return [_default_local_instance(port)]

    if not isinstance(raw, list):
        base.logger.warning(
            "[CONFIG] %s must be a JSON LIST of {name, host, port, concurrency} entries - using the default local instance 127.0.0.1:%d",
            path, port,
        )
        return [_default_local_instance(port)]

    instances: list[LlamaServerInstance] = []
    seen: set[tuple[str, int]] = set()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            base.logger.warning("[CONFIG] llama_servers.json entry #%d is not an object - skipped", i)
            continue
        host = str(entry.get("host") or "").strip()
        port_raw = entry.get("port")
        name = str(entry.get("name") or "").strip()
        if not host:
            base.logger.warning("[CONFIG] llama_servers.json entry #%d has no 'host' - skipped", i)
            continue
        # bool is a subclass of int in Python - reject it explicitly.
        if isinstance(port_raw, bool) or not isinstance(port_raw, int) or not (0 < port_raw < 65536):
            base.logger.warning(
                "[CONFIG] llama_servers.json entry #%d has an invalid 'port' (%r) - skipped", i, port_raw
            )
            continue
        key = ("127.0.0.1" if host.lower() == "localhost" else host.lower(), port_raw)
        if key in seen:
            base.logger.warning("[CONFIG] llama_servers.json duplicate host:port %s:%d - deduped", host, port_raw)
            continue
        seen.add(key)
        loopback = host.lower() in ("127.0.0.1", "localhost", "::1")
        concurrency = parse_instance_concurrency(entry, loopback=loopback, index=i,
                                                 default_parallel=parallel, max_concurrency=max_concurrency)
        instances.append(
            LlamaServerInstance(name or f"{host}:{port_raw}", host, port_raw, concurrency,
                                thinking=parse_thinking(entry, "llama_servers.json", i))
        )

    if not instances:
        base.logger.warning(
            "[CONFIG] %s has no valid entries - using the default local instance 127.0.0.1:%d "
            "(the file is kept; add a {name, host, port, concurrency} entry to configure more instances)",
            path, port,
        )
        return [_default_local_instance(port)]

    return instances