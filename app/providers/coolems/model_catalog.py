"""Model catalog - local disk models merged with models served by remote nodes.

The brain may not hold every model on disk, so entries come from the llama provider's
disk scan plus every model a configured backend reports via /props.model_path. Each entry
carries served_by (per-node slots/health), served, online_slots, model_key and thinking
(the merged ThinkingPolicy description for that model). Deduplicated by canonical model
key, preferring the disk entry. The profile filter is applied last - authorization is by
filename (see auth_gateway).
"""

import logging
import time
from typing import List

from app.providers.llama.backend_registry import get_registry
from app.providers.llama.model_identity import model_key as model_key_of
from app.providers.llama.thinking import ThinkingPolicy

logger = logging.getLogger("COOLEMS.Provider.ModelCatalog")


# Cache for the UNFILTERED catalog: build_model_catalog runs on every auth handshake and on
# every fleet_status push, and each build walks the disk + the whole backend registry. The
# profile filter is applied per-call on top of the cached list (in-memory, no I/O).
#
# The cache is keyed by (server_provider, REGISTRY STATE SIGNATURE) with a TTL on top: a
# health flip, a slot/busy change or a model change invalidates it by construction, so the
# hub no longer has to force a rebuild on every push, while the TTL still bounds staleness
# of the parts the signature cannot see (a new .gguf on disk).
_CATALOG_TTL_SEC = 60.0
_catalog_cache: dict = {"ts": 0.0, "provider": None, "sig": None, "catalog": None}


def _registry_signature():
    """Everything the catalog copies out of the registry, as a cheap comparable tuple.

    ~120 entries of scalars - microseconds, and no I/O. Two builds with the same signature
    produce the same catalog, which is what makes the cached list safe to reuse.
    """
    reg = get_registry()
    if reg is None:
        return None
    return tuple(
        (key, bool(b.healthy), b.model_key, int(b.capacity), int(b.busy),
         b.ctx_per_slot, b.model_label, getattr(b, "model_alias", "") or "")
        for key, b in reg.backends.items()
    )


async def _build_unfiltered_catalog(server_provider) -> List[dict]:
    """Unfiltered model list for *server_provider*, cached for _CATALOG_TTL_SEC.

    Entries are copied on the way out: callers must never be able to mutate what the next
    caller sees (the list used to be rebuilt per call, so aliasing would be a new hazard).
    """
    now = time.monotonic()
    signature = _registry_signature()
    cached = _catalog_cache["catalog"]
    if (cached is not None and _catalog_cache["provider"] is server_provider
            and _catalog_cache["sig"] == signature
            and (now - _catalog_cache["ts"]) < _CATALOG_TTL_SEC):
        # Shallow copy per entry: callers mutate their copy (served/online_slots math is
        # already baked in, but the picker adds UI fields), never our shared list.
        return [dict(e) for e in cached]
    catalog = await _build_unfiltered_catalog_now(server_provider)
    _catalog_cache["ts"] = time.monotonic()
    _catalog_cache["provider"] = server_provider
    _catalog_cache["sig"] = signature
    _catalog_cache["catalog"] = catalog
    return [dict(e) for e in catalog]


async def _local_model_list(local) -> List[dict]:
    """The local engine's model list, without a /v1/models round trip when it can skip one.

    Only the llama engine takes *probe_loaded*: that probe fills a per-file "loaded" flag
    which this module derives from registry health instead, and on a down node it costs the
    whole connect timeout right inside the auth handshake. The hosted/Strata engines list
    their ENDPOINT instead of a disk, so their listing stays as it was.
    """
    try:
        return await local.get_models_list(probe_loaded=False)
    except TypeError:  # engine without the flag (Strata / DeepSeek / OpenAI listing)
        return await local.get_models_list()


async def _build_unfiltered_catalog_now(server_provider) -> List[dict]:
    """Rebuild the unfiltered catalog from disk + the backend registry (uncached)."""
    disk_models = []
    if server_provider is not None:
        try:
            disk_models = await _local_model_list(server_provider._get_local_provider())
        except Exception as e:  # pragma: no cover - disk scan must never break auth/models
            logger.warning("[CATALOG] local model scan failed: %s", e)

    by_key: dict[str, dict] = {}
    for raw in disk_models:
        if not isinstance(raw, dict):
            continue
        key = model_key_of(raw.get("name", ""))
        if not key:
            continue
        entry = dict(raw)
        entry.setdefault("size", 0)
        entry["served_by"] = []
        entry["model_key"] = key
        by_key[key] = entry

    reg = get_registry()
    policies: dict[str, list] = {}
    if reg is not None:
        for b in reg.backends.values():
            if not b.model_key:
                continue
            entry = by_key.get(b.model_key)
            if entry is None:
                entry = {
                    "name": b.model_label or b.model_key,
                    "size": 0,
                    "folder": None,
                    "on_disk": False,
                    "loaded": False,
                    "served_by": [],
                    "model_key": b.model_key,
                }
                by_key[b.model_key] = entry
            entry["served_by"].append({
                "name": b.instance.name,
                "host": b.instance.host,
                "port": b.instance.port,
                "slots": b.capacity,
                "healthy": bool(b.healthy),
                "busy": b.busy,
                "local": bool(b.local),
            })
            # "loaded" keeps its old meaning: loaded on the LOCAL node (the ⬤ marker).
            # Fleet availability is expressed by "served"/"online_slots" instead, so two
            # remote groups do not both pretend to be "the loaded model".
            if b.healthy and b.local:
                entry["loaded"] = True
            # What a request to this model may control about reasoning, discovered
            # from the serving node's chat template.
            policies.setdefault(b.model_key, []).append(b.thinking)

    # The engine's own served name (its /props.model_alias, e.g. Strata's configured
    # model_name) is not the catalog identity: the model is the GGUF file on disk. The
    # endpoint's /v1/models listing surfaces that served name as a row of its own - fold
    # that row into the backend's file-based entry so the picker shows one model, under
    # the file name profile authorization and the CLIENT use.
    if reg is not None:
        for b in reg.backends.values():
            alias_key = model_key_of(getattr(b, "model_alias", "") or "")
            if not alias_key or alias_key == b.model_key:
                continue
            alias_entry = by_key.get(alias_key)
            if alias_entry is None or alias_entry.get("on_disk"):
                continue
            primary = by_key.get(b.model_key)
            if primary is not None and not primary.get("folder"):
                primary["folder"] = alias_entry.get("folder")
            by_key.pop(alias_key)

    # (2026-11 dynamic backend) A down endpoint contributes nothing live, so its models
    # would vanish. The last-known cache restores them as offline entries (served=False) so
    # the picker still lists them, grayed out. Only the dynamic fleet consults the cache:
    # single-kind modes keep their existing (non-persistent) behavior.
    if reg is not None and getattr(reg, "kind", "") == "dynamic":
        from app.providers.llama.backend_model_cache import remembered_models
        for offline in remembered_models():
            key = offline.get("model_key")
            if key and key not in by_key:
                by_key[key] = offline

    catalog = []
    for entry in by_key.values():
        served = entry.get("served_by") or []
        online_slots = sum(int(s.get("slots") or 0) for s in served if s.get("healthy"))
        entry["online_slots"] = online_slots
        entry["served"] = online_slots > 0
        entry.setdefault("loaded", False)
        # Offer only what every serving node accepts. A model with no serving node keeps
        # the "nothing discovered" policy: the picker shows the control as unavailable
        # instead of promising levels we cannot honor. reg.thinking_for_model() keeps a
        # DeepSeek policy's canonical->effort mapping (plain merge would lose it).
        entry["thinking"] = (reg.thinking_for_model(entry.get("model_key") or "").describe()
                             if reg is not None
                             else ThinkingPolicy.merge(policies.get(entry.get("model_key"), [])).describe())
        catalog.append(entry)

    # Served models first, then alphabetical - stable picker order.
    catalog.sort(key=lambda e: (not e.get("served"), str(e.get("name", "")).lower()))
    return catalog


async def build_model_catalog(server_provider, user_info=None) -> List[dict]:
    """Return the model list for *user_info* (None = unfiltered, for internal checks)."""
    catalog = await _build_unfiltered_catalog(server_provider)
    if user_info is not None and server_provider is not None:
        try:
            catalog = server_provider._auth_gateway.get_allowed_models(user_info, catalog)
        except Exception as e:
            logger.error("[CATALOG] profile filter failed (%s) - returning no models", e)
            return []
    return catalog


def model_names(catalog: List[dict]) -> List[str]:
    """Plain filename list (used by auth_ok / logs)."""
    return [str(m.get("name", "")) for m in catalog if m.get("name")]


async def available_models_hint(server_provider, user_info=None) -> str:
    """User-filtered 'what can you use right now' hint for error frames.

    Never expose model names a profile is not allowed to see: the catalog is filtered
    before formatting. Server LOGS may still use registry.describe_models() (operator
    visibility), but client-facing messages use this.
    """
    catalog = await build_model_catalog(server_provider, user_info)
    served = [m for m in catalog if m.get("served")]
    if not served:
        return "no model is currently served"
    return ", ".join(
        f"{m.get('name')} ({m.get('online_slots', 0)} slot(s))" for m in served
    )
