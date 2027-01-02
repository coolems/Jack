"""One LLM backend instance (host:port).

LlmBackend tracks a single llama.cpp / Strata / DeepSeek / OpenAI endpoint: provider
handle, health, busy counter, discovered capacity (/props.total_slots), per-slot
context, loaded model, llama.cpp build and its ThinkingPolicy. LOCAL instances are
reconciled at boot by the node launcher; remote and hosted instances are attach-only.
"""

import asyncio
import logging
import time
from typing import Optional

from config import (
    LlamaServerInstance,
    strata_auth_headers,
    deepseek_auth_headers,
    openai_auth_headers,
    LLAMA_MAX_CONCURRENCY,
    LLAMA_SERVER_PARALLEL,
    CONTEXT_WINDOW_TOKENS,
)
from ..model_identity import model_basename, model_key as model_key_of
from ..thinking import ThinkingPolicy
from ._singleton import get_registry

logger = logging.getLogger("COOLEMS.Provider.Llama.Registry")


def _is_local(host: str) -> bool:
    """Local instances are the ones we may spawn processes for."""
    return host.lower() in ("127.0.0.1", "localhost", "::1")


def _hosted_child_instance(endpoint_instance, model_key: str, ctx):
    """The instance of one hosted model's routable child backend (DeepSeek or OpenAI).

    Same endpoint identity (host/port/base_url/api_key/thinking override) plus the model id,
    so the child's api_url still resolves to the endpoint and its key is the model's queue key.
    """
    from config import DeepSeekServerInstance, OpenAIServerInstance

    cls = OpenAIServerInstance if endpoint_instance.kind == "openai" else DeepSeekServerInstance
    return cls(
        f"{endpoint_instance.name}:{model_key}",
        endpoint_instance.host, endpoint_instance.port,
        endpoint_instance.concurrency, endpoint_instance.thinking,
        api_key=endpoint_instance.api_key, ctx_per_slot=ctx,
        base_url=endpoint_instance.base_url, model_id=model_key,
    )


def _startup_reasoning_enabled() -> bool:
    """True when a llama node we spawn is started with --reasoning.

    That flag is startup-only: llama.cpp separates reasoning into reasoning_content even for
    a template with no request knob, so the UI can display thinking but no request can turn
    it off. Read lazily so a test or CLI override of config is honored.
    """
    try:
        import config as _cfg
        return bool(getattr(_cfg, "LLAMA_SERVER_REASONING", False))
    except Exception:  # pragma: no cover - defensive
        return False




class LlmBackend:
    """One backend from config/llama_servers.json, config/strata_servers.json,
    config/deepseek_servers.json or config/openai_servers.json.

    A DeepSeek/OpenAI entry is an ENDPOINT (one hosted base_url). Because one endpoint
    serves several model ids, the registry expands it into one routable child backend per
    model (registry.sync_hosted_models) - the endpoint entry stays in registry.endpoints
    and owns the /models probe; the children own queue groups.
    """

    def __init__(self, instance: LlamaServerInstance, allow_spawn: bool = True):
        self.instance = instance
        self.model_id: Optional[str] = getattr(instance, "model_id", None)
        self.key = (instance.host.lower(), instance.port, self.model_id) if self.model_id \
            else (instance.host.lower(), instance.port)
        self.api_url: str = instance.api_url
        self.local: bool = _is_local(instance.host)
        # (2026-11 strata / deepseek / openai) Backend kind: "llama" for llama-server,
        # "strata" for a Strata endpoint, "deepseek"/"openai" for the hosted APIs. All
        # authenticated kinds are attach-only, so the brain only probes them and signs
        # every request.
        self.kind: str = getattr(instance, "kind", "llama")
        self.is_hosted: bool = self.kind in ("deepseek", "openai")
        self.api_key: Optional[str] = getattr(instance, "api_key", None)
        self.headers: Optional[dict] = (
            (openai_auth_headers if self.kind == "openai" else deepseek_auth_headers)(self.api_key)
            if self.is_hosted else strata_auth_headers(self.api_key))
        # LOCAL llama nodes may be spawned by us; everything else (remotes, Strata, DeepSeek)
        # is ATTACH-ONLY: a failed probe must never start or restart a process we do not own.
        # allow_spawn is False for the "dynamic" fleet: it never spawns, it only attaches to
        # whatever is already available (a down local llama node stays down and grayed out).
        self.spawnable: bool = allow_spawn and self.local and self.kind == "llama"
        # (2026-10-25) True only when WE launched this instance's llama-server at boot
        # (tracked Popen in process_mgmt). Attached foreign nodes keep False so stop_all()
        # and the discovery relaunch never kill a node an admin started.
        self.spawned_by_us: bool = False
        self.healthy: Optional[bool] = None      # None = not probed yet
        self.busy: int = 0                       # requests currently running on this backend
        self._provider = None                    # lazy LlamaProvider handle

        # --- discovered via /props (2026-10 fleet) --------------------------------
        self.total_slots: Optional[int] = None   # what llama.cpp reports (--parallel N)
        # n_ctx of ONE slot. A configured value on the instance (llama_node.json /
        # strata_servers.json 'ctx_per_slot') is the starting point; /props overwrites it
        # with what the node actually reports.
        self.ctx_per_slot: Optional[int] = getattr(instance, "ctx_per_slot", None)
        self.model_key: str = ""                 # canonical routing key (see model_identity)
        self.model_label: str = ""               # display basename
        # The name the endpoint itself serves the model under (/props.model_alias, from the
        # engine's own config). It can differ from the GGUF file name; requests to that
        # endpoint must carry this id. Empty when the endpoint reports none.
        self.model_alias: str = ""
        self.build: str = ""                     # llama.cpp build_info
        # What this node's baked chat template lets a request control about reasoning.
        # Discovered from /props (template text + caps), never hardcoded: one model offers
        # enable_thinking + reasoning_effort in its own words, another only a toggle,
        # another nothing at all. An entry's optional 'thinking' block pins it.
        self.thinking: ThinkingPolicy = ThinkingPolicy.none()
        self.thinking_override = getattr(instance, "thinking", None)
        self.props_at: float = 0.0
        self.props_error: str = ""
        # Discovery-driven spawn: how many times we relaunched a LOCAL instance to match
        # its reported slot count after booting with the LLAMA_SERVER_PARALLEL fallback.
        # Capped so a pathological /props can never cause a restart loop.
        self._discovery_relaunches = 0
        # One-shot operator warnings (a 30 s poll must not repeat them forever).
        self._warned_slots = False
        self._warned_ctx = False
        self._warned_cap = False
        self._warned_props = False
        self._warned_thinking = False

        # --- DeepSeek endpoint state -------------------------------------------
        # On an ENDPOINT backend (model_id None): the parsed /models entries. A child
        # backend (model_id set) mirrors its endpoint's health and carries that model's
        # context window + thinking policy.
        self.endpoint_models: list = []
        self.parent: Optional["LlmBackend"] = None

        # --- error provenance (shown in the fleet table / error frames) ------------
        self.last_error: str = ""
        self.error_count: int = 0

        # Set/cleared by probe_health; workers wait on this instead of polling.
        # NOTE: asyncio.Event binds to the loop that first WAITS on it, not at creation,
        # so creating it on the boot loop and waiting on the serving loop is safe.
        self._healthy_event = asyncio.Event()
        # Serializes "restart this LOCAL node" between the slots' pre-flight/stall paths.
        # Without it, two workers could kill/spawn the same process at the same time.
        self.restart_lock = asyncio.Lock()

    @property
    def label(self) -> str:
        return f"{self.instance.name} ({self.instance.host}:{self.instance.port})"

    # --- capacity ---------------------------------------------------------------

    @property
    def configured_capacity(self) -> Optional[int]:
        """Explicit cap from config (local AND remote). None = DISCOVERED from /props."""
        return self.instance.concurrency

    @property
    def capacity(self) -> int:
        """Concurrent-request capacity for routing: discovered /props.total_slots when no config
        value is set; otherwise min(config value, reported) so we never over-admit. Never exceeds
        LLAMA_MAX_CONCURRENCY.
        """
        configured = self.configured_capacity
        reported = self.total_slots if self.total_slots and self.total_slots > 0 else None
        if configured is None:
            cap = reported or 1
        elif reported is None:
            cap = configured
        else:
            cap = min(configured, reported)
        return max(1, min(int(cap), LLAMA_MAX_CONCURRENCY))

    def provider(self):
        """Lazy per-instance provider handle (thin URL-bound wrapper — cheap to create).

        Kind decides the class: llama nodes get LlamaProvider, Strata endpoints get
        StrataProvider, DeepSeek endpoints get DeepSeekProvider (its own body transform).
        """
        if self._provider is None:
            from config import PROVIDER_DEFAULT_TIMEOUT
            if self.kind == "strata":
                from ...strata.provider import StrataProvider
                self._provider = StrataProvider(self.api_url, PROVIDER_DEFAULT_TIMEOUT,
                                                headers=self.headers)
            elif self.kind == "deepseek":
                from ...deepseek.provider import DeepSeekProvider
                self._provider = DeepSeekProvider(self.api_url, PROVIDER_DEFAULT_TIMEOUT,
                                                  headers=self.headers)
            elif self.kind == "openai":
                from ...openai.provider import OpenAIProvider
                self._provider = OpenAIProvider(self.api_url, PROVIDER_DEFAULT_TIMEOUT,
                                                headers=self.headers)
            else:
                from ..provider import LlamaProvider
                self._provider = LlamaProvider(self.api_url, PROVIDER_DEFAULT_TIMEOUT)
        return self._provider

    def serves_model(self, model_key: str) -> bool:
        """True when requests for this canonical model key may run on this backend.

        A DeepSeek ENDPOINT backend serves every model its /models lists, so it answers True
        for any of them; its per-model CHILD backend is the exact match. Routing uses the
        children, so an endpoint-level match never runs a request itself.
        """
        if not model_key:
            return False
        key = model_key_of(model_key)
        if self.model_id is not None:
            return key == self.model_key
        if self.is_hosted:
            return any(m["key"] == key for m in self.endpoint_models)
        if key == self.model_key:
            return True
        # The endpoint's own served name (its /props.model_alias) is the same model.
        return bool(self.model_alias) and key == model_key_of(self.model_alias)

    def request_model(self, model: str) -> str:
        """The model id to put in this endpoint's request body.

        The endpoint's /props answer is the authority: an engine that serves the model
        under its own name (Strata reports it as model_alias, from its config model_name)
        rejects the catalog file name, so the request carries the reported alias instead.
        Nothing is hardcoded - an endpoint that reports no alias gets *model* unchanged.
        Only a model this backend actually serves may be rewritten: a foreign name
        (model not served here) must go out unchanged so the endpoint rejects it rather
        than silently answering with a different model.
        """
        if not self.model_alias or not self.serves_model(model):
            return model
        return self.model_alias

    # --- discovery (/props) -------------------------------------------------------

    async def refresh_props(self) -> bool:
        """Read /props: slots, per-slot context, loaded model and llama.cpp build.

        This is how the brain learns what a node runs. Failures are recorded in props_error but
        never mark a backend unhealthy - /health owns that decision.
        """
        from ..http_client import get_async_client
        try:
            client = await get_async_client()
            resp = await client.get(f"{self.api_url}/props", timeout=5.0, headers=self.headers)
            if resp.status_code != 200:
                self.props_error = f"/props HTTP {resp.status_code}"
                return False
            data = resp.json()
        except Exception as e:
            self.props_error = str(e)
            return False

        try:
            slots = data.get("total_slots")
            if isinstance(slots, int) and not isinstance(slots, bool) and slots > 0:
                self.total_slots = slots

            dgs = data.get("default_generation_settings") or {}
            ctx = dgs.get("n_ctx") if isinstance(dgs, dict) else None
            if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
                self.ctx_per_slot = ctx

            raw_model = data.get("model_path") or data.get("model_alias") or ""
            if raw_model:
                self.model_label = model_basename(str(raw_model))
                self.model_key = model_key_of(str(raw_model))
            else:
                # /props without a model means the node is loading or running in router
                # mode. Never keep a previous model key: routing an old-model request
                # here would answer with the wrong model. Treat it as not routable.
                self.props_error = "/props has no model_path"
                return False

            alias = data.get("model_alias")
            self.model_alias = str(alias).strip() if isinstance(alias, str) else ""

            self.build = str(data.get("build_info") or "")
            # Thinking controls read from the template text itself (the only trustworthy
            # source) and folded with chat_template_caps; an entry's 'thinking' block pins
            # anything it states.
            #
            # A policy demoted at runtime (streaming._demote_thinking: the endpoint rejected
            # our thinking keys) survives this re-discovery - otherwise the props poll would
            # resurrect a knob proved broken and every turn would fail again. An operator
            # 'thinking' block overrides that: pinning it states the controls really work.
            demoted = self.thinking if self.thinking.source == "runtime" else None
            policy = ThinkingPolicy.from_props(data, model_name=self.model_label or raw_model)
            if not policy.supported:
                # A dialect-label chat_template (Basalt Qwen4) names no template words; its
                # effort tiers are in the /v1/models row's `reasoning` block instead.
                reasoning = await self._models_reasoning(client, data, raw_model)
                if reasoning:
                    policy = ThinkingPolicy.from_props(
                        data, model_name=self.model_label or raw_model, reasoning=reasoning)
            resolved = ThinkingPolicy.from_override(self.thinking_override, policy)
            if demoted is not None and self.thinking_override is None:
                self.thinking = demoted
            else:
                self.thinking = resolved
                if resolved.source in ("template", "models") and not self._warned_thinking:
                    self._warned_thinking = True
                    logger.info(
                        "[REGISTRY] %s thinking controls: %s%s (model values %s)",
                        self.label, resolved.levels(),
                        f" preserve={resolved.preserve}" if resolved.preserve else "",
                        resolved.efforts or "none",
                    )
        except Exception as e:  # malformed /props payload - keep whatever we already had
            self.props_error = f"unparseable /props: {e}"
            return False

        # A node that exposes no template knob can still SEPARATE reasoning out when it
        # was started with --reasoning (LLAMA_SERVER_REASONING): nothing can then turn
        # thinking off per request, but the UI may still offer to display it.
        if self.thinking.source == "none" and _startup_reasoning_enabled():
            self.thinking = ThinkingPolicy(
                emit_only=True, source="emit",
                hint="reasoning is separated by the node's --reasoning flag; "
                     "the request cannot change it")

        self.props_at = time.time()
        self.props_error = ""

        # One-shot sanity warnings: warn when the node runs fewer slots or a smaller
        # context than its config implies. This is the "what do I fix" information for
        # operators, logged once per backend (a 30 s poll must not flood the log).
        if (self.local and self.total_slots is not None and self.configured_capacity is not None
                and self.total_slots < self.configured_capacity and not self._warned_slots):
            self._warned_slots = True
            logger.warning(
                "[REGISTRY] %s reports %d slot(s) but config asks for %d - routing will "
                "use %d (restart the instance to get the configured slots)",
                self.label, self.total_slots, self.configured_capacity, self.capacity,
            )
        if (self.total_slots is not None and self.total_slots > LLAMA_MAX_CONCURRENCY
                and not self._warned_cap):
            self._warned_cap = True
            logger.warning(
                "[REGISTRY] %s reports %d slots - capped at LLAMA_MAX_CONCURRENCY=%d",
                self.label, self.total_slots, LLAMA_MAX_CONCURRENCY,
            )
        if (self.ctx_per_slot is not None and self.ctx_per_slot < CONTEXT_WINDOW_TOKENS
                and not self._warned_ctx):
            self._warned_ctx = True
            logger.warning(
                "[REGISTRY] %s has %d ctx/slot, below CONTEXT_WINDOW_TOKENS=%d - the context "
                "guard will use the node's real value for requests routed here",
                self.label, self.ctx_per_slot, CONTEXT_WINDOW_TOKENS,
            )
        return True

    async def _models_reasoning(self, client, props: dict, raw_model: str) -> Optional[dict]:
        """The model's `reasoning` block from this endpoint's /v1/models row.

        An endpoint whose /props chat_template is a dialect label (Basalt Qwen4: "qwen4
        encoder (...)") states its effort tiers only here (supported_efforts/default_effort,
        probed by the endpoint against its own encoder). Only asked when /props advertises
        reasoning-effort support, and best-effort: None (no block, HTTP error, ambiguous rows)
        leaves the /props policy as it was.
        """
        caps = props.get("chat_template_caps")
        if not isinstance(caps, dict) or not caps.get("supports_reasoning_effort"):
            return None
        try:
            resp = await client.get(f"{self.api_url}/v1/models", timeout=5.0,
                                    headers=self.headers)
            if resp.status_code != 200:
                return None
            rows = resp.json().get("data") or []
        except Exception as e:  # never fail the /props discovery over this probe
            logger.debug("[REGISTRY] %s /v1/models reasoning probe failed: %s", self.label, e)
            return None
        wanted = {str(props.get("model_alias") or ""), str(raw_model or ""),
                  str(self.model_label or "")} - {""}
        candidates = [(str(row.get("id") or ""), row["reasoning"])
                      for row in rows
                      if isinstance(row, dict) and isinstance(row.get("reasoning"), dict)]
        for row_id, reasoning in candidates:
            if row_id in wanted:
                return reasoning
        return candidates[0][1] if len(candidates) == 1 else None

    # --- health ---------------------------------------------------------------

    async def probe_health(self) -> bool:
        """One health round-trip; marks healthy/unhealthy.

        llama/Strata: /health (+ /props on success). DeepSeek/OpenAI endpoint: GET /models is
        the health probe AND the discovery step - it lists the model ids this account serves,
        each becoming a routable child backend (registry.sync_hosted_models). A child backend
        just mirrors its endpoint's health.

        Discovery is refreshed before the healthy flag/event is published, so workers waking on
        the event already see the current model key and capacity.
        """
        if self.parent is not None:
            self.healthy = bool(self.parent.healthy)
            if self.healthy:
                self._healthy_event.set()
            else:
                self._healthy_event.clear()
            return bool(self.healthy)

        if self.is_hosted:
            return await self._probe_hosted()

        from ..http_client import get_async_client
        from ..health import health_loading_reason
        loading = ""
        try:
            client = await get_async_client()
            resp = await client.get(f"{self.api_url}/health", timeout=5.0, headers=self.headers)
            ok = resp.status_code == 200
            if ok:
                # Basalt: 200 with "loaded": false is a model still LOADING - not routable
                # (requests would get 503, and /props blocks until the load ends).
                try:
                    loading = health_loading_reason(resp.json())
                except Exception:
                    loading = ""
                if loading:
                    ok = False
        except Exception as e:
            logger.debug("[REGISTRY] %s health probe failed: %s", self.label, e)
            ok = False

        previous = bool(self.healthy)
        if ok:
            # Capacity/model are owned by the node: refresh so slots and model changes
            # are picked up automatically (30 s by default). If /props fails we do NOT
            # route here: a stale model_key could send the wrong model to this node.
            props_ok = await self.refresh_props()
            self.healthy = bool(props_ok)
            if not props_ok and not getattr(self, "_warned_props", False):
                self._warned_props = True
                _hint = ("" if self.headers or self.kind != "strata" else
                         " - this Strata endpoint has NO Bearer key (set 'api_key' in "
                         "config/strata_servers.json or config.STRATA_API_KEY)")
                logger.warning(
                    "[REGISTRY] %s answers /health but /props failed (%s)%s - not routing to it "
                    "until /props works (a stale model key would misroute requests)",
                    self.label, self.props_error or "unknown error", _hint,
                )
        else:
            self.healthy = False
            if loading:
                self.last_error = loading

        if self.healthy:
            self._healthy_event.set()
        else:
            self._healthy_event.clear()

        if self.healthy != previous:
            state = "HEALTHY" if self.healthy else "UNHEALTHY"
            note = "" if self.spawnable else (
                " (remote — attach-only)" if self.kind == "llama" else f" ({self.kind.title()} — attach-only)")
            logger.info("[REGISTRY] Backend %s is now %s%s", self.label, state, note)
            self._notify_health_changed()
        return bool(self.healthy)

    async def _probe_hosted(self) -> bool:
        """GET /models: health + model discovery for a DeepSeek/OpenAI endpoint.

        The hosted APIs have no /health or /props, so the model list IS the health answer:
        a 200 with at least one model means the account is reachable and routable. Each
        model becomes a child backend (one queue group + workers per id), so switching
        models is picking another id - nothing is loaded or reloaded.
        """
        if self.kind == "openai":
            from ...openai.models import fetch_models
        else:
            from ...deepseek.models import fetch_models

        try:
            models = await fetch_models(self.api_url, self.headers)
        except Exception as e:
            logger.debug("[REGISTRY] %s /models probe failed: %s", self.label, e)
            self.props_error = str(e)
            models = []

        if not models:
            self.props_error = self.props_error or "/models returned no models"
            if not getattr(self, "_warned_props", False):
                self._warned_props = True
                _key_hint = ("config/openai_servers.json or config.OPENAI_API_KEY"
                             if self.kind == "openai"
                             else "config/deepseek_servers.json or config.DEEPSEEK_API_KEY")
                logger.warning(
                    "[REGISTRY] %s answered no models (%s)%s - not routing to it until "
                    "GET /models works (set 'api_key' in %s)",
                    self.label, self.props_error,
                    "" if self.headers else " - this endpoint has NO Bearer key",
                    _key_hint,
                )
            if self.parent is None:
                self._set_endpoint_health(False)
            else:
                self.healthy = False
                self._healthy_event.clear()
            return False

        self.endpoint_models = models
        self.props_at = time.time()
        self.props_error = ""
        if self.parent is None:
            self._set_endpoint_health(True)
        else:
            self.healthy = True
            self._healthy_event.set()
        return True

    def _set_endpoint_health(self, ok: bool) -> None:
        """Publish an endpoint's health onto every child model backend it owns."""
        reg = get_registry()
        children = reg.children_of(self) if reg is not None else []
        previous = bool(self.healthy)
        self.healthy = bool(ok)
        if self.healthy:
            self._healthy_event.set()
        else:
            self._healthy_event.clear()
        for c in children:
            c.healthy = bool(ok)
            if ok:
                c._healthy_event.set()
            else:
                c._healthy_event.clear()
        if self.healthy != previous:
            state = "HEALTHY" if self.healthy else "UNHEALTHY"
            note = "" if self.spawnable else (
                " (remote — attach-only)" if self.kind == "llama"
                else f" ({self.kind.title()} — attach-only)")
            logger.info("[REGISTRY] Backend %s is now %s%s", self.label, state, note)
            self._notify_health_changed()

    def _notify_health_changed(self) -> None:
        """Tell the registry a health transition happened (drives the fleet_status push)."""
        reg = get_registry()
        if reg is not None:
            reg.fire_health_change()

    async def wait_healthy(self, timeout: Optional[float] = None) -> bool:
        """Block until this backend is healthy. Workers call this BEFORE taking work so a
        dead node never consumes a queued request just to fail it."""
        if self.healthy:
            return True
        try:
            await asyncio.wait_for(self._healthy_event.wait(), timeout)
            return bool(self.healthy)
        except asyncio.TimeoutError:
            return False

    def bump_error(self, message: str) -> None:
        """Record a failure against this node (for the table and error frames)."""
        self.last_error = str(message or "")[:500]
        self.error_count += 1

    def mark_unhealthy(self, reason: str = "") -> None:
        """Immediately take this node out of routing (a failed request beats a 30 s poll).

        The health poller re-probes and will bring it back automatically when it recovers.
        A hosted model child shares its endpoint's fate: a failure there (bad key,
        unreachable host) takes the whole endpoint down, so every model group goes with it.
        """
        if self.parent is not None:
            self.parent.mark_unhealthy(reason)
            return
        if reason:
            self.bump_error(reason)
        was_healthy = bool(self.healthy)
        if was_healthy:
            logger.warning("[REGISTRY] %s marked UNHEALTHY now: %s", self.label, reason or "request failed")
        self.healthy = False
        self._healthy_event.clear()
        if self.is_hosted:
            self._set_endpoint_health(False)
        elif was_healthy:
            self._notify_health_changed()

    def info(self) -> dict:
        """Compact node identity attached to error/done frames and logs."""
        return {
            "name": self.instance.name,
            "host": self.instance.host,
            "port": self.instance.port,
            "kind": self.kind,
            "model": self.model_label or self.model_key,
            "model_key": self.model_key,
            "slots": self.capacity,
            "ctx_per_slot": self.ctx_per_slot,
            "build": self.build,
            "thinking": self.thinking.describe(),
        }

    # --- lifecycle ------------------------------------------------------------

    async def ensure_started(self) -> bool:
        """Make sure this instance is up: local = reconcile (attach or spawn), remote = probe.

        The spawn --parallel count is the explicit config value, else LLAMA_SERVER_PARALLEL;
        after /props lands the discovered total_slots owns routing capacity.
        """
        if not self.spawnable:
            return await self.probe_health()

        # (2026-10-25) Node-launcher reconcile when a VALID node config describes THIS port.
        # When it does, its verdict is FINAL: auto_start=false must never be overridden by a
        # legacy spawn, and a failed reconcile (foreign process on the port, model missing...)
        # must not be papered over by spawning with generic defaults - the health poller
        # keeps probing so a manually-fixed node comes back without a SERVER restart.
        from .. import node_launcher
        cfg = None
        try:
            if node_launcher.load_raw_config() is not None:
                cfg = node_launcher.load_config()
        except RuntimeError as e:
            logger.warning("[REGISTRY] %s unreadable/invalid (%s) - using the legacy spawn path",
                           self.label, e)

        use_node_cfg = (cfg is not None and int(cfg["port"]) == self.instance.port)
        if use_node_cfg:
            try:
                spawned, ok = await node_launcher.ensure_local_node(self.instance)
            except Exception as e:  # pragma: no cover - defensive (ensure never raises)
                logger.error("[REGISTRY] %s node-launcher reconcile failed: %s", self.label, e)
                spawned, ok = False, False
            self.spawned_by_us = bool(spawned and ok)
            if not ok:
                self.healthy = False
                return False
            # Same ordering rule as probe_health: discovery BEFORE workers can wake.
            props_ok = await self.refresh_props()
            self.healthy = bool(props_ok)
            if self.healthy:
                self._healthy_event.set()
            else:
                self._healthy_event.clear()
            return bool(self.healthy)

        from ..server import start_server
        launch_slots = self.configured_capacity or LLAMA_SERVER_PARALLEL
        ok = await start_server(
            self.api_url,
            host=self.instance.host,
            port=self.instance.port,
            concurrency=launch_slots,
        )
        if not ok:
            self.healthy = False
            return False

        # Legacy path spawned it ourselves (start_server tracks the Popen).
        self.spawned_by_us = True

        # Same ordering rule as probe_health: discovery BEFORE workers can wake.
        props_ok = await self.refresh_props()

        # Discovery-driven relaunch (only when the operator gave no explicit value AND the
        # server's real slot count differs from what we launched with). The terminate+respawn
        # happens ONLY inside that branch: a matching report must never kill a healthy server.
        reported = self.total_slots if isinstance(self.total_slots, int) and self.total_slots > 0 else None
        need_relaunch = bool(
            props_ok and self.configured_capacity is None and reported is not None
            and reported != launch_slots
        )

        if need_relaunch:
            if self._discovery_relaunches < 2:
                # NOTE: start_server() fast-paths "we already own a tracked process", so we
                # must terminate our OWN process first to force a real respawn with the new
                # --parallel. Under restart_lock so a worker-side pre-flight/stall restart of
                # this node can never interleave with this relaunch (see streaming.py).
                from ..process_mgmt import (_server_processes, _get_server_process,
                                           _terminate_process, wait_for_port_free_async)
                async with self.restart_lock:
                    if not (self.spawned_by_us or _get_server_process(self.key) is not None):
                        # (2026-10-25) ATTACHED node we did not spawn - NEVER kill it.
                        logger.warning(
                            "[REGISTRY] %s reports %d slot(s) but was launched with --parallel %d "
                            "- it is an ATTACHED node we did not spawn, so it is NOT killed; "
                            "routing capacity follows /props",
                            self.label, reported, launch_slots,
                        )
                    else:
                        logger.info(
                            "[REGISTRY] %s reports %d slot(s) but was launched with --parallel %d "
                            "(no explicit 'concurrency' in config) - relaunching with the discovered count",
                            self.label, reported, launch_slots,
                        )
                        _proc = _server_processes.get(self.key)
                        if _proc is not None and _proc.poll() is None:
                            logger.info("[REGISTRY] %s terminating our tracked llama-server (PID %d) "
                                        "for a discovery relaunch", self.label, _proc.pid)
                            await asyncio.to_thread(_terminate_process, _proc)
                        # Wait for the port to actually free: start_server()'s fast path would
                        # otherwise attach to whatever still answers /health instead of respawning.
                        if not await wait_for_port_free_async(self.instance.port):
                            logger.warning("[REGISTRY] %s port %d still busy after terminate - "
                                           "marking node DOWN; health poller will retry",
                                           self.label, self.instance.port)
                            ok = False   # we killed our own server and the port is still taken
                        else:
                            self._discovery_relaunches += 1
                            ok = await start_server(
                                self.api_url,
                                host=self.instance.host,
                                port=self.instance.port,
                                concurrency=reported,
                            )
                if not ok:
                    logger.warning("[REGISTRY] %s relaunch with discovered slots failed - "
                                   "node is DOWN now; health poller will retry", self.label)
            else:
                logger.warning(
                    "[REGISTRY] %s still reports %d slot(s) after %d discovery relaunch(es) - "
                    "stopping automatic relaunches; routing capacity follows /props",
                    self.label, reported, self._discovery_relaunches,
                )

        self.healthy = bool(props_ok and ok)
        if self.healthy:
            self._healthy_event.set()
        else:
            self._healthy_event.clear()
        return bool(self.healthy)

    def acquire(self) -> None:
        """Mark one request as running on this backend (capacity accounting)."""
        self.busy += 1

    def release(self) -> None:
        if self.busy > 0:
            self.busy -= 1


