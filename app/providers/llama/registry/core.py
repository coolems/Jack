"""Multi-instance LLM backend registry.

LlmBackendRegistry: start_all/stop_all, a periodic health+props poller, a
capacity-aware acquisition helper and a snapshot for logs and the table. stop_all
terminates only backends we spawned (spawned_by_us=True with a tracked Popen).
"""

import asyncio
import logging
import time
from typing import Optional

from config import (
    LlamaServerInstance,
    get_llama_server_instances,
    get_strata_server_instances,
    get_basalt_server_instances,
    get_deepseek_server_instances,
    get_openai_server_instances,
    CONTEXT_WINDOW_TOKENS,
)
from ..model_state import key_for_api_url
from ..model_identity import model_key as model_key_of
from ..thinking import ThinkingPolicy
from app.logging_config import current_mode, is_verbose

from .backend import LlmBackend, _hosted_child_instance

logger = logging.getLogger("COOLEMS.Provider.Llama.Registry")


# Strong references for health-change listener tasks. asyncio keeps only WEAK references to
# tasks, so a listener task that nobody else holds could be garbage collected before it runs
# (documented CPython caveat). Parked here until done.
_listener_tasks: set[asyncio.Task] = set()




class LlmBackendRegistry:
    """All configured backends, started together and health-polled.

    from_config(kind="strata") builds the same registry over config/strata_servers.json:
    every backend then reports kind="strata" and is attach-only.
    from_config(kind="deepseek"/"openai") builds it over the matching servers.json: each
    entry is a hosted ENDPOINT. Because one endpoint serves several model ids, the registry
    keeps the endpoint in ``endpoints`` (it owns the /models probe) and expands it into one
    routable CHILD backend per model id in ``backends`` (one queue group + workers per id),
    so the picker can switch between models and routing stays exact.
    from_config(kind="dynamic") merges all four config files into one mixed fleet.
    """

    def __init__(self, instances: list[LlamaServerInstance], spawn_enabled: bool = True):
        # Source of truth the registry was built from ("llama" | "strata" | "deepseek" |
        # "dynamic"). Set by from_config(); "mixed" for direct construction. build_model_catalog
        # reads it to decide whether to merge the last-known offline models.
        self.kind: str = "mixed"
        # (2026-11 strata outage) Health-change listeners: async callbacks(snapshot)
        # fired when a backend flips healthy/unhealthy and on each poller heartbeat.
        # The WS layer subscribes here to push live 'fleet_status' frames to clients.
        self._health_change_cbs: list = []
        # de-dup by key (loader already dedupes; defensive for direct construction)
        seen = set()
        self.backends: dict[tuple, LlmBackend] = {}
        # Hosted ENDPOINT backends (model_id None): probe /models and own their children.
        self.endpoints: dict[tuple, LlmBackend] = {}
        for inst in instances:
            b = LlmBackend(inst, allow_spawn=spawn_enabled)
            if b.key not in seen:
                seen.add(b.key)
                if b.is_hosted and b.model_id is None:
                    self.endpoints[b.key] = b
                else:
                    self.backends[b.key] = b

    @classmethod
    def from_config(cls, kind: str = "llama") -> "LlmBackendRegistry":
        """Build the registry from a fresh read of the backend's config file.

        ``kind`` selects the source of truth: "local" -> config/llama_servers.json +
        config/strata_servers.json + the Basalt provider configs merged into one LOCAL fleet
        (llama entries spawn-or-attach, strata and basalt entries attach-only), "llama" ->
        config/llama_servers.json, "strata" -> config/strata_servers.json, "basalt" -> the
        Basalt provider configs, "deepseek" -> config/deepseek_servers.json, "openai" ->
        config/openai_servers.json (attach-only hosted endpoints, expanded per served model
        id), "dynamic" -> all of them merged into one mixed fleet (local + deepseek +
        openai; the picker lists every model any endpoint serves). The dynamic fleet is
        ATTACH-ONLY even for local llama nodes: it never spawns a service, it only uses what
        is already available (a down node stays down and its models gray out in the picker).
        """
        if kind == "strata":
            instances = get_strata_server_instances()
        elif kind == "basalt":
            instances = get_basalt_server_instances()
        elif kind == "deepseek":
            instances = get_deepseek_server_instances()
        elif kind == "openai":
            instances = get_openai_server_instances()
        elif kind in ("local", "dynamic"):
            # Basalt endpoints come from the provider configs and keep their own kind.
            # Their host:port is also listed in local_servers.json (added when the provider
            # config was created) - dropping those entries from the llama/strata lists keeps
            # the basalt instance as the one the registry attaches to instead of a spawnable
            # llama node on the same port.
            basalt_instances = list(get_basalt_server_instances())
            basalt_keys = {(i.host.lower(), i.port) for i in basalt_instances}
            instances = basalt_instances + [
                i for i in get_llama_server_instances()
                if (i.host.lower(), i.port) not in basalt_keys
            ] + [
                i for i in get_strata_server_instances()
                if (i.host.lower(), i.port) not in basalt_keys
            ]
            if kind == "dynamic":
                instances += (
                    list(get_deepseek_server_instances())
                    + list(get_openai_server_instances())
                )
        else:
            instances = get_llama_server_instances()
        reg = cls(instances, spawn_enabled=(kind != "dynamic"))
        reg.kind = kind
        return reg

    # --- hosted model expansion (DeepSeek / OpenAI) --------------------------

    def sync_hosted_models(self) -> int:
        """Create/update one routable child backend per model id of every hosted endpoint.

        Idempotent: an existing child for a model id is updated in place (its ctx and
        thinking follow the latest /models entry, its health follows the endpoint); a model
        that disappeared from /models loses its child, so its queue group stops being
        advertised. Returns the number of child backends now routable.
        """
        for endpoint in self.endpoints.values():
            for m in endpoint.endpoint_models:
                key = (endpoint.instance.host.lower(), endpoint.instance.port, m["key"])
                child = self.backends.get(key)
                if child is None:
                    inst = endpoint.instance
                    child = LlmBackend(_hosted_child_instance(inst, m["key"], m["ctx"]))
                    child.parent = endpoint
                    self.backends[key] = child
                    # DEBUG: one line PER MODEL per boot (100+ with a full OpenAI account).
                    # The fleet table below already lists every routable model ('full' sees these).
                    logger.debug("[REGISTRY] %s model '%s' is routable (%s)",
                                 endpoint.kind, m["id"], endpoint.label)
                else:
                    child.ctx_per_slot = m["ctx"] or child.ctx_per_slot
                child.model_key = m["key"]
                child.model_label = m["id"]
                child.model_aliases = set()
                child.thinking = m["thinking"]
                if endpoint.thinking_override is not None:
                    child.thinking = type(m["thinking"]).from_override(
                        endpoint.thinking_override, child.thinking)
                child.healthy = bool(endpoint.healthy)
                if child.healthy:
                    child._healthy_event.set()
                else:
                    child._healthy_event.clear()

            gone = [k for k, b in self.backends.items()
                    if b.parent is endpoint and not any(
                        m["key"] == b.model_key for m in endpoint.endpoint_models)]
            for k in gone:
                b = self.backends.pop(k)
                logger.info("[REGISTRY] %s model '%s' is no longer served - its queue "
                            "group is removed (%s)", endpoint.kind, b.model_label, endpoint.label)

        return len(self.backends)

    # --- accessors ------------------------------------------------------------

    def primary(self) -> LlmBackend:
        """First configured backend - the entry single-instance code paths use.
        """
        if self.backends:
            return next(iter(self.backends.values()))
        return next(iter(self.endpoints.values()))

    def get_by_key(self, key: tuple) -> Optional[LlmBackend]:
        return self.backends.get(key) or self.endpoints.get(key)

    def get_for_api_url(self, api_url: str, model: str = "") -> Optional[LlmBackend]:
        """The backend a request for *api_url* (and optionally *model*) will run on.

        llama/Strata: the (host, port) entry. Hosted (DeepSeek/OpenAI): the per-model CHILD
        backend when a model is named (exact ctx + thinking for that id), else the endpoint
        itself.
        """
        k = key_for_api_url(api_url)
        if not k:
            # A hosted URL with no explicit port ("https://api.deepseek.com") has no
            # (host, port) key - match the backend whose api_url IS this endpoint instead,
            # so DeepSeek routing, health and thinking stay exact.
            wanted = (api_url or "").strip().rstrip("/").lower()
            k = next((b.key[:2] for b in list(self.endpoints.values()) + list(self.backends.values())
                      if b.api_url.rstrip("/").lower() == wanted), None)
            if not k:
                return None
        endpoint = self.endpoints.get(k)
        if endpoint is not None and model:
            want = model_key_of(model)
            child = self.backends.get((k[0], k[1], want))
            if child is not None:
                return child
        backend = self.backends.get(k) or endpoint
        if backend is None and model:
            want = model_key_of(model)
            for b in self.backends.values():
                if b.key[:2] == k and b.serves_model(want):
                    return b
        return backend

    def children_of(self, endpoint: LlmBackend) -> list[LlmBackend]:
        """The per-model child backends of one hosted (DeepSeek/OpenAI) endpoint."""
        return [b for b in self.backends.values() if b.parent is endpoint]

    def healthy_backends(self) -> list[LlmBackend]:
        return [b for b in self.backends.values() if b.healthy]

    def backends_for_model(self, model: str) -> list[LlmBackend]:
        """Backends whose discovered model matches *model* (healthy or not).

        Matches the canonical key AND the endpoint's alias ids, so a
        client that picked the alias from ``/v1/models`` lands in this backend's queue.
        """
        want = model_key_of(model)
        if not want:
            return []
        return [b for b in self.backends.values() if b.serves_model(want)]

    def model_configured(self, model: str) -> bool:
        """True when at least one node is CONFIGURED for this model (healthy or not)."""
        return bool(self.backends_for_model(model))

    def canonical_model_key(self, model: str) -> str:
        """The queue key a request for *model* must use.

        Workers poll one queue per backend's canonical model_key, so an alias id from the client
        is re-keyed to the group that serves it. Falls back to the caller's key when no backend
        claims the model, which is then reported as "no node serves this".
        """
        want = model_key_of(model)
        if not want:
            return ""
        for b in self.backends.values():
            if b.serves_model(want):
                return b.model_key
        return want

    def model_healthy(self, model: str) -> bool:
        """True when at least one HEALTHY node serves this model."""
        return any(b.healthy for b in self.backends_for_model(model))

    def describe_models(self) -> str:
        """Human-readable model groups for 'no node serves X' errors and logs."""
        groups: dict[str, dict] = {}
        for b in self.backends.values():
            key = b.model_key or "?"
            g = groups.setdefault(key, {"nodes": 0, "healthy": 0, "slots": 0})
            g["nodes"] += 1
            g["slots"] += b.capacity
            if b.healthy:
                g["healthy"] += 1
        if not groups:
            return "none"
        return ", ".join(
            f"{key} ({g['healthy']}/{g['nodes']} node(s) up, {g['slots']} slot(s))"
            for key, g in sorted(groups.items())
        )

    def acquire_backend(self, model: str = "") -> Optional[LlmBackend]:
        """Least-busy HEALTHY backend WITH A FREE SLOT (FIFO tie-break by config order).

        Kept as the capacity-aware acquisition helper; the worker pool uses one worker
        per slot, so this is mainly used by diagnostics/future routing code.
        """
        want = model_key_of(model) if model else ""
        candidates = [
            b for b in self.backends.values()
            if b.healthy and b.busy < b.capacity and (not want or b.serves_model(want))
        ]
        if not candidates:
            return None
        order = list(self.backends.values())
        pick = min(candidates, key=lambda b: (b.busy / max(1, b.capacity), order.index(b)))
        pick.acquire()
        return pick

    def total_slots(self) -> int:
        return sum(b.capacity for b in self.backends.values() if b.healthy)

    def effective_context_window(self) -> int:
        """Smallest healthy per-slot context of the INTERCHANGEABLE llama pool.

        The client trims prompts against this figure at load time, and a prompt sent to
        the llama pool may land on any healthy node, so the minimum over that pool is the
        only safe global number (a prompt sized for 181k would overflow a 64k node).

        Hosted children (OpenAI / DeepSeek) and Strata endpoints are NOT part of that pool:
        each serves its own model with its own window, so folding them in produced a
        meaningless global minimum - gpt-4o's 128000 made a 1M-token request look 92% full
        and tripped the client's context guardian while >900K tokens were free. The window
        that really matters for a request travels in its own stats frame
        (TokenStats.context_window of the backend that served it).
        """
        vals = [b.ctx_per_slot for b in self.backends.values()
                if b.kind == "llama" and b.healthy and b.ctx_per_slot and b.ctx_per_slot > 0]
        return min(vals) if vals else CONTEXT_WINDOW_TOKENS

    def _row(self, b: LlmBackend) -> dict:
        """One fleet-table row for a backend or a hosted endpoint."""
        return {
            "name": b.instance.name,
            "host": b.instance.host,
            "port": b.instance.port,
            "kind": b.kind,
            "local": b.local,
            "healthy": bool(b.healthy),
            "configured": b.configured_capacity,
            "slots": b.capacity,
            "reported_slots": b.total_slots,
            "ctx_per_slot": b.ctx_per_slot,
            "model": b.model_label,
            "model_key": b.model_key,
            "model_aliases": sorted(b.model_aliases),
            "build": b.build,
            "busy": b.busy,
            "error": b.props_error or b.last_error,
            "error_count": b.error_count,
            # what a request to this node may control about reasoning
            "thinking": b.thinking.describe(),
        }

    def snapshot(self) -> list[dict]:
        """Per-backend state for the table / logs / error frames.

        Routable backends (one per model for hosted endpoints) plus any hosted endpoint with
        no children yet - that row is the endpoint itself, so a down endpoint still shows its
        error instead of an empty table.
        """
        rows = [self._row(b) for b in self.backends.values()]
        for e in self.endpoints.values():
            if not self.children_of(e):
                rows.append(self._row(e))
        return rows

    def thinking_for_model(self, model: str) -> ThinkingPolicy:
        """Thinking policy of every node serving *model*, merged (ThinkingPolicy.merge).

        The intersection: the catalog must offer only levels every serving node accepts, or a
        request routed to the weaker node fails at template render time. Healthy state is
        irrelevant - a node that is merely down still defines what the template allows.

        Hosted policies merge through their own .merge (DeepSeekThinkingPolicy /
        OpenAIThinkingPolicy) so the merged policy keeps the canonical->effort mapping
        (ThinkingPolicy.merge builds a plain policy, which would lose it and send an
        effort the API does not accept).
        """
        policies = [b.thinking for b in self.backends_for_model(model)]
        if policies and all(type(p).__name__ in ("DeepSeekThinkingPolicy", "OpenAIThinkingPolicy")
                            for p in policies):
            return type(policies[0]).merge(policies)
        return ThinkingPolicy.merge(policies)

    # --- lifecycle ------------------------------------------------------------

    async def _probe_one(self, backend: LlmBackend) -> bool:
        try:
            return await backend.probe_health()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("[REGISTRY] probe error for %s: %s", backend.label, e)
            return False

    async def probe_all(self) -> list[tuple[LlmBackend, bool]]:
        """Probe every routable backend + every hosted endpoint, IN PARALLEL.

        A fleet of down nodes would otherwise cost 5 s each (connect timeout) before the
        server can accept its first client. Hosted endpoints are probed (GET /models)
        and their per-model children are (re)built from the answer afterwards.
        """
        targets = [e for e in self.endpoints.values()] + [
            b for b in self.backends.values() if b.parent is None
        ]
        results = await asyncio.gather(*(self._probe_one(b) for b in targets)) if targets else []
        if self.endpoints:
            self.sync_hosted_models()
        self._remember_models()
        # Heartbeat: push a fresh fleet snapshot even when nothing flipped (keeps an open
        # outage dialog's slot counts / busy state current between transitions).
        self.fire_health_change()
        return list(zip(targets, results))

    def log_fleet_table(self, title: str = "LLAMA FLEET") -> None:
        """Log the fleet state: ONE summary line in min/med, the full table in full mode.

        The table is one row per routable model - 100+ rows with a hosted endpoint's whole
        catalogue - so it is debugging detail, not a lifecycle event: med keeps the counts,
        full keeps every row.
        """
        rows = self.snapshot()
        if current_mode() == "min":
            return   # min keeps ERRORS only - not even the summary survives the root level
        if not is_verbose():
            logger.info("%s: %d endpoint(s)/model group(s), %d healthy, %d healthy slot(s)",
                        title, len(rows), sum(1 for r in rows if r["healthy"]), self.total_slots())
            return
        logger.info("=" * 78)
        logger.info("%s (%d node(s), %d healthy slot(s) total):",
                    title, len(rows), self.total_slots())
        for r in rows:
            if r["healthy"]:
                state = "READY "
            elif r["healthy"] is False:
                state = "DOWN  "
            else:
                state = "?     "
            ctx = f"{r['ctx_per_slot']}" if r["ctx_per_slot"] else "?"
            slots = f"{r['slots']}/{r['reported_slots'] or r['configured'] or '?'}"
            logger.info(
                "  %-12s %-21s %s slots %-7s ctx/slot %-7s %-28s %s%s",
                r["name"], f"{r['host']}:{r['port']}", state, slots, ctx,
                (r["model"] or "(unknown model)"), (r["build"] or ""),
                f"  busy={r['busy']}" if r["healthy"] else
                (f"  err={r['error'][:60]}" if r["error"] else ""),
            )
        logger.info("=" * 78)

    def _kinds(self) -> set[str]:
        """Every backend kind present, endpoints included (a down hosted endpoint
        still has no children yet, and its wording must not fall back to 'llama')."""
        kinds = {b.kind for b in self.backends.values()}
        kinds |= {e.kind for e in self.endpoints.values()}
        return kinds

    def registry_title(self) -> str:
        """Operator-facing registry title naming the config file the backends came from."""
        kinds = self._kinds()
        if kinds == {"strata"}:
            return "STRATA BACKEND REGISTRY (from config/strata_servers.json)"
        if kinds == {"basalt"}:
            return "BASALT BACKEND REGISTRY (from the provider configs)"
        if kinds == {"deepseek"}:
            return "DEEPSEEK BACKEND REGISTRY (from config/deepseek_servers.json)"
        if kinds == {"openai"}:
            return "OPENAI BACKEND REGISTRY (from config/openai_servers.json)"
        if kinds == {"llama"}:
            return "LLAMA BACKEND REGISTRY (from config/llama_servers.json)"
        return "LLM BACKEND REGISTRY (mixed: " + ", ".join(sorted(kinds)) + ")"

    def backend_noun(self) -> str:
        """Client-facing wording for a serving backend, chosen by kind.

        The wording differs per kind because what the user must do differs: start a llama
        node, start Strata, or fix the key of a hosted DeepSeek endpoint.
        """
        kinds = self._kinds()
        if kinds == {"strata"}:
            return "Strata endpoint"
        if kinds == {"basalt"}:
            return "Basalt endpoint"
        if kinds == {"deepseek"}:
            return "DeepSeek endpoint"
        if kinds == {"openai"}:
            return "OpenAI endpoint"
        if kinds == {"llama"}:
            return "llama node"
        return "backend"

    def _remember_models(self) -> None:
        """Persist last-known served models (see backend_model_cache.remember).

        Best-effort and lazy-imported: a cache write failure or an import problem must never
        disturb health probing or routing.
        """
        try:
            from ..backend_model_cache import remember
            remember(self)
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("[REGISTRY] last-known model cache update skipped: %s", e)

    async def _start_one(self, backend: LlmBackend) -> tuple[LlmBackend, bool]:
        """ensure_started() behind a failure boundary (one dead node never stops the boot)."""
        try:
            return backend, bool(await backend.ensure_started())
        except Exception as e:  # pragma: no cover - defensive
            logger.error("[REGISTRY] %s startup failed: %s", backend.label, e)
            backend.healthy = False
            return backend, False

    async def start_all(self) -> bool:
        """Start/attach every configured instance and log the fleet summary.

        ATTACH-ONLY work (hosted endpoints, remotes, the whole dynamic fleet) runs in ONE
        concurrent wave: each probe is an independent HTTP round trip, and a down endpoint
        costs its full connect timeout (5 s blackholed, ~2 s on a refused loopback port), so
        serialising the waves paid that timeout twice. Local SPAWNABLE nodes stay sequential
        - they launch processes that bind ports and claim VRAM, where a burst of parallel
        spawns is not worth the risk.

        Hosted endpoints are expanded into their per-model child backends right after the
        wave, so the fleet summary lists one group per served model id.

        Returns True when at least one backend is healthy (the SERVER can serve).
        """
        # Computed BEFORE probing: hosted CHILDREN (parent set) only appear in
        # sync_hosted_models(), so a top-level backend either has a parent already or never
        # will - the split is known from config and needs no probe result.
        top_level = [b for b in self.backends.values() if b.parent is None]
        attach_only = [b for b in top_level if not b.spawnable]
        spawnable = [b for b in top_level if b.spawnable]

        results = list(await asyncio.gather(
            *(self._start_one(e) for e in self.endpoints.values()),
            *(self._start_one(b) for b in attach_only),
        ))
        if self.endpoints:
            self.sync_hosted_models()

        for b in spawnable:            # local nodes: one at a time (processes, ports, VRAM)
            results.append(await self._start_one(b))

        self.log_fleet_table(self.registry_title())

        # Persist what we discovered so a down endpoint's models still gray out after a
        # restart (they are only learned when the endpoint answers, which a down one never does).
        self._remember_models()

        any_ok = any(ok for _, ok in results)
        if not any_ok:
            logger.error("[REGISTRY] No backend is available - chat requests will fail "
                         "until one becomes healthy")
        return any_ok

    async def stop_all(self) -> None:
        """Stop the instances WE spawned; remotes and attached nodes keep running.

        Only backends with spawned_by_us=True and a live tracked Popen are terminated.
        Attach-only backends (spawnable=False: remotes and every Strata endpoint) are skipped.
        """
        from ..process_mgmt import _server_processes, _terminate_process
        for b in self.backends.values():
            if not b.spawnable:
                continue
            proc = _server_processes.get(b.key)
            if proc is None or proc.poll() is not None:
                continue
            if not b.spawned_by_us:
                logger.info("[REGISTRY] Leaving attached local node %s (PID %d) RUNNING - "
                            "the SERVER did not spawn it", b.label, proc.pid)
                continue
            logger.info("[REGISTRY] Stopping local backend %s we spawned (PID %d)", b.label, proc.pid)
            await asyncio.to_thread(_terminate_process, proc)

    # --- health poller ----------------------------------------------------------

    def start_health_poller(self, interval_sec: int = 30) -> Optional[asyncio.Task]:
        """Background task re-probing every backend (and refreshing its /props).

        Safe to call again on a DIFFERENT event loop: the SERVER boots on one temporary
        asyncio.run loop and then serves on another, so a poller bound to the boot loop
        would die there and freeze health + capacity forever.
        """
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - no loop, nothing we can schedule
            logger.warning("[REGISTRY] start_health_poller called without a running loop")
            return None

        task = getattr(self, "_poller_task", None)
        if task is not None and not task.done() and task.get_loop() is running:
            return task  # already polling on this loop
        if task is not None and not task.done():
            logger.info("[REGISTRY] Replacing health poller bound to a different event loop")
            task.cancel()

        async def _poll_loop():
            while True:
                await asyncio.sleep(interval_sec)
                # Parallel probes: one dead/slow node must not delay the others.
                await self.probe_all()

        self._poller_task = asyncio.create_task(_poll_loop(), name="llama-registry-health-poller")
        logger.info("[REGISTRY] Health poller started (every %ds)", interval_sec)
        return self._poller_task

    def stop_health_poller(self) -> None:
        task = getattr(self, "_poller_task", None)
        if task is not None and not task.done():
            task.cancel()

    # --- health-change listeners (2026-11 strata outage) --------------------------

    def add_health_change_listener(self, cb) -> None:
        """Register an async callback(snapshot) fired on every health transition and on each
        health-poller heartbeat. The callback receives the fleet snapshot (list of dicts)."""
        if cb not in self._health_change_cbs:
            self._health_change_cbs.append(cb)

    def remove_health_change_listener(self, cb) -> None:
        try:
            self._health_change_cbs.remove(cb)
        except ValueError:
            pass

    def fire_health_change(self, snapshot: Optional[list] = None) -> None:
        """Schedule every listener with the current snapshot. Best-effort: a listener error
        or a missing running loop must never disturb health polling."""
        if snapshot is None:
            snapshot = self.snapshot()
        for cb in list(self._health_change_cbs):
            coro = None
            try:
                coro = cb(snapshot)
            except Exception as e:  # pragma: no cover - defensive
                logger.debug("[REGISTRY] health-change listener error: %s", e)
                continue
            if coro is None or not hasattr(coro, "__await__"):
                continue
            try:
                task = asyncio.get_running_loop().create_task(coro)
            except RuntimeError:  # pragma: no cover - no running loop (sync caller)
                try:
                    task = asyncio.ensure_future(coro)
                except RuntimeError:
                    task = None
            if task is not None:
                _listener_tasks.add(task)
                task.add_done_callback(_listener_tasks.discard)

    # (2026-10 fleet) Model switching was REMOVED: each node is started with a fixed
    # model, and requests are routed to the model group they name. Nothing reloads llama
    # during serving.


# ---------------------------------------------------------------------------
