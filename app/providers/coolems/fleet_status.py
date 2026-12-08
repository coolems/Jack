"""Push live fleet health to attached WebSocket clients (2026-11 strata outage).

The registry fires its health-change listeners when a backend flips healthy/unhealthy and
on every health-poller heartbeat. This module subscribes one listener (wired in
server_provider._ensure_chat_queue) and, for each attached client, rebuilds the
profile-filtered model catalog and pushes a 'fleet_status' frame so an open outage dialog
can update in place instead of polling.
"""

import asyncio
import json
import logging

logger = logging.getLogger("COOLEMS.Provider.FleetStatus")


class FleetStatusHub:
    """Tracks attached direct-WS sockets and relay links for fleet_status pushes."""

    def __init__(self):
        self._direct: list = []      # [(ws, user_info), ...]
        self._relay_ws: list = []    # relay sockets (their clients live on ws._relay_client_keys)
        self._broadcasting = False
        self._rerun = False
        # (2026-12-08 reconnect-storm fix) Last pushed catalog signature per subscriber.
        # A poller HEARTBEAT with no change re-pushes nothing; only real transitions do.
        self._last_sig: dict = {}    # id(ws_or_relay_entry) -> signature string

    # --- subscription ----------------------------------------------------------

    def register_direct(self, ws, user_info) -> None:
        if not any(w is ws for w, _ in self._direct):
            self._direct.append((ws, user_info))
            self._last_sig.pop(id(ws), None)  # fresh socket gets the next push unconditionally

    def unregister_direct(self, ws) -> None:
        self._direct = [(w, u) for w, u in self._direct if w is not ws]
        self._last_sig.pop(id(ws), None)

    def register_relay(self, ws) -> None:
        if not any(w is ws for w in self._relay_ws):
            self._relay_ws.append(ws)
            self._last_sig.pop(id(ws), None)

    def unregister_relay(self, ws) -> None:
        self._relay_ws = [w for w in self._relay_ws if w is not ws]
        self._last_sig.pop(id(ws), None)

    def has_subscribers(self) -> bool:
        return bool(self._direct) or bool(self._relay_ws)

    # --- broadcast --------------------------------------------------------------

    async def broadcast(self, server_provider, snapshot=None) -> None:
        """Push one 'fleet_status' frame to every subscriber (coalesced: concurrent
        requests run once, then once more if another arrived while broadcasting)."""
        if self._broadcasting:
            self._rerun = True
            return
        self._broadcasting = True
        try:
            while True:
                self._rerun = False
                await self._broadcast_once(server_provider, snapshot)
                if not self._rerun:
                    break
        finally:
            self._broadcasting = False

    @staticmethod
    def _signature(models) -> str:
        """Compact fingerprint of a filtered model list (name + served state + per-node busy).

        Busy is folded in so a heartbeat that only changed a node's in-flight count still
        pushes (the poller's heartbeat exists to keep busy/slot counts current). Without it,
        busy changes between transitions would be silently dropped and the UI would go stale.
        """
        parts = []
        for m in models:
            if not isinstance(m, dict):
                continue
            served = [s for s in (m.get("served_by") or []) if isinstance(s, dict)]
            busy = ".".join(str(int(s.get("busy") or 0)) for s in served)
            parts.append(
                f"{m.get('name', '')}:{int(bool(m.get('served')))}:"
                f"{m.get('online_slots', 0)}:{busy}"
            )
        return "|".join(parts)

    async def _broadcast_once(self, server_provider, snapshot) -> None:
        if not self.has_subscribers():
            return
        from .model_catalog import build_model_catalog, invalidate_cache
        # The registry fires this after a health flip AND on every poller heartbeat. A
        # catalog cached up to _CATALOG_TTL_SEC earlier could still carry the OLD
        # served/online_slots state, so force a fresh build per push. The per-subscriber
        # signature below then skips only the SEND for an unchanged heartbeat (2026-12-08
        # reconnect-storm fix); the probe cost is bounded by the 3 s /v1/models timeout in
        # llama/health.py, not by this module.
        invalidate_cache()
        try:
            catalog = await build_model_catalog(server_provider, None)
        except Exception as e:  # pragma: no cover - a scan failure must not kill the poller
            logger.warning("[FLEET-STATUS] catalog build failed: %s", e)
            return

        for ws, user_info in list(self._direct):
            allowed = self._allowed(server_provider, user_info, catalog)
            sig = self._signature(allowed)
            if self._last_sig.get(id(ws)) == sig:
                continue  # unchanged heartbeat - nothing new for this subscriber
            ok = await self._safe_send(ws, {"type": "fleet_status", "models": allowed})
            if ok:
                self._last_sig[id(ws)] = sig

        if self._relay_ws:
            from .ws_brain_relay.relay_handlers import _resolve_relay_client_user_info
            for ws in list(self._relay_ws):
                client_keys = dict(getattr(ws, "_relay_client_keys", None) or {})
                for cid in list(client_keys):
                    user_info = await _resolve_relay_client_user_info(
                        ws, {"_relay_from": cid}, server_provider)
                    if not user_info:
                        continue
                    allowed = self._allowed(server_provider, user_info, catalog)
                    sig = f"{id(ws)}|{cid}|{self._signature(allowed)}"
                    if self._last_sig.get(sig) == sig:
                        continue
                    ok = await self._relay_safe_send(ws, {
                        "type": "fleet_status", "models": allowed,
                    }, cid)
                    if ok:
                        self._last_sig[sig] = sig

    def _allowed(self, server_provider, user_info, catalog):
        try:
            return server_provider._auth_gateway.get_allowed_models(user_info, catalog)
        except Exception as e:
            logger.warning("[FLEET-STATUS] profile filter failed (%s) - sending no models", e)
            return []

    async def _safe_send(self, ws, frame) -> bool:
        """Send one frame; prune dead subscribers. Returns True when it went out."""
        # (2026-12-08 reconnect-storm fix) A failed send means the peer is gone. The entry
        # used to stay registered forever, so every later push paid a doomed send on it
        # and the subscriber list grew without bound during the socket-churn window.
        try:
            await ws.send(json.dumps(frame))
            return True
        except Exception as e:
            logger.debug("[FLEET-STATUS] send failed (%s) - dropping this subscriber", e)
            self._direct = [(w, u) for w, u in self._direct if w is not ws]
            if ws in self._relay_ws:
                self._relay_ws.remove(ws)
            self._last_sig.pop(id(ws), None)
            return False

    async def _relay_safe_send(self, ws, frame, cid) -> bool:
        """Relay variant of _safe_send: drop only the relay link on failure."""
        from .ws_brain_relay.relay_handlers import _relay_send
        try:
            await _relay_send(ws, frame, cid)
            return True
        except Exception as e:
            logger.debug("[FLEET-STATUS] relay send failed (%s) - dropping relay link", e)
            self._relay_ws = [w for w in self._relay_ws if w is not ws]
            return False


_hub: FleetStatusHub | None = None


def get_hub() -> FleetStatusHub:
    global _hub
    if _hub is None:
        _hub = FleetStatusHub()
    return _hub
