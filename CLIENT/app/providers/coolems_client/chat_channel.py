"""Persistent authenticated direct-WS CHAT channel — one per conversation.

Every chat call used to open a FRESH direct WebSocket: TLS handshake + auth frame + one
request + close, once per model call (a 30-iteration agentic turn paid 30 handshakes).
The SERVER's direct-WS loop already serves many `request` frames on one authenticated
connection (multi-chat enqueue by owner key = conn_id|conv_id), so a conversation keeps
ONE socket and sends its next request on it.

SERVER frames carry no request id, so a socket carries ONE in-flight request at a time:
the pool is keyed by (provider, conversation). A conversation that already has a request
in flight (or a SERVER that refuses the extra connection, e.g. profile max_connections
already used by the control channel) falls back to the one-shot connection - nothing is
ever serialized behind another stream and behaviour without the channel is unchanged.

Any failure during a request drops the socket (it may still hold trailing frames of the
failed request); the next request reconnects.
"""

import asyncio
import json
import logging
import time

from . import (
    NoServerReachable,
    _check_protocol,
    apply_auth_info,
    open_with_failover,
)
from .errors import BackendUnavailableError, ServerUnreachableError, StreamStalledError
from .stream_core import UserCancelled, stream_chat_request

logger = logging.getLogger("COOLEMS.Provider.CoolemsClient")

# An idle conversation socket is closed after this long (checked on the next acquire).
CHAT_CHANNEL_IDLE_SEC = 300.0
# Max live conversation sockets per provider (least-recently-used idle one is retired).
CHAT_CHANNEL_MAX = 4


class ChannelAuthRejected(Exception):
    """SERVER refused the persistent connection during auth (limit reached, bad key, ...)."""

    def __init__(self, response):
        self.response = response
        super().__init__(str(response))


class ChannelBusy(Exception):
    """This channel already has a request in flight (caller uses a one-shot connection)."""


class ChatChannel:
    """One persistent authenticated direct-WS socket for one conversation."""

    def __init__(self, provider, conv_id: str):
        self._provider = provider
        self.conv_id = conv_id
        self._ws = None
        self._lock = asyncio.Lock()
        self._last_used = time.monotonic()
        self._retired = False       # set when the pool wants this channel gone

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def _socket_alive(self) -> bool:
        ws = self._ws
        if ws is None:
            return False
        return not getattr(ws, "closed", True)  # websockets: .closed True once closed

    async def _teardown(self):
        """Close + forget the socket (idempotent)."""
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def close(self):
        """Retire the channel. A busy one finishes its request first (see stream())."""
        self._retired = True
        if not self.busy:
            await self._teardown()

    async def ensure(self):
        """Return the live authenticated socket, connecting + authenticating when needed."""
        if self._socket_alive():
            return self._ws
        await self._teardown()

        provider = self._provider
        from client_config import PROTOCOL_VERSION

        candidates = provider._get_ws_candidates()
        ws, ws_url = await open_with_failover(
            candidates, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        )
        try:
            api_key = provider._load_api_key()
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                      "protocol_version": PROTOCOL_VERSION}))
            raw = await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout)
            auth_response = json.loads(raw)
        except BaseException:
            await self._close_socket(ws)
            raise
        if auth_response.get("type") != "auth_ok":
            await self._close_socket(ws)
            raise ChannelAuthRejected(auth_response)
        try:
            _check_protocol(auth_response, "persistent chat WS")
            apply_auth_info(auth_response, "persistent chat WS")
        except BaseException:
            await self._close_socket(ws)
            raise

        self._ws = ws
        logger.info(f"[CLIENT] Persistent chat WS established at {ws_url} (conv={self.conv_id or '-'})")
        return ws

    @staticmethod
    async def _close_socket(ws):
        try:
            await ws.close()
        except Exception:
            pass

    async def stream(self, model: str, messages, ui_websocket, *, temperature: float = 0.7,
                     enable_thinking=False, tools=None, stop_event=None):
        """Run one request on this channel's socket. Raises ChannelBusy when in flight."""
        if self._lock.locked():
            raise ChannelBusy()
        async with self._lock:
            self._last_used = time.monotonic()
            try:
                ws = await self.ensure()
                result = await stream_chat_request(
                    self._provider, ws, model=model, messages=messages,
                    ui_websocket=ui_websocket, temperature=temperature,
                    enable_thinking=enable_thinking, conv_id=self.conv_id,
                    tools=tools, stop_event=stop_event, close_on_stop=False,
                    label="persistent chat WS",
                )
            except UserCancelled as e:
                # Reusable only when the SERVER sent its terminal frame; otherwise the
                # socket still holds (or lost) the stopped request's stream.
                if not getattr(e, "socket_clean", False):
                    await self._teardown()
                raise
            except BaseException:
                # Any failure leaves the socket in an unknown state - drop it, so the next
                # request always starts from a clean, freshly authenticated connection.
                await self._teardown()
                raise
            finally:
                self._last_used = time.monotonic()
                if self._retired:
                    await self._teardown()
            return result


# ---------------------------------------------------------------------------
# Pool: one channel per (provider, conversation)
# ---------------------------------------------------------------------------

_channels: dict[tuple[int, str], ChatChannel] = {}


def _provider_channels(provider) -> list:
    return [ch for ch in list(_channels.values()) if ch._provider is provider]


def _drop(ch: ChatChannel) -> None:
    key = (id(ch._provider), ch.conv_id)
    if _channels.get(key) is ch:
        _channels.pop(key, None)


async def acquire_chat_channel(provider, conv_id: str | None) -> ChatChannel:
    """Return the channel for (provider, conversation), pruning stale ones first."""
    # Stale entries whose provider object was replaced at the same id() - just forget.
    for key, ch in list(_channels.items()):
        if key[0] == id(provider) and ch._provider is not provider:
            _channels.pop(key, None)

    now = time.monotonic()
    # 1) Retired channels, and idle ones past the TTL, are closed and forgotten.
    for ch in _provider_channels(provider):
        if ch._retired or (not ch.busy and now - ch._last_used > CHAT_CHANNEL_IDLE_SEC):
            _drop(ch)
            await ch.close()

    key = (id(provider), conv_id or "")
    ch = _channels.get(key)
    if ch is not None and ch._provider is provider:
        return ch

    # 2) Cap: retire the least-recently-used idle channels when the pool is full.
    live = _provider_channels(provider)
    overflow = len(live) - CHAT_CHANNEL_MAX + 1
    if overflow > 0:
        idle = sorted((c for c in live if not c.busy), key=lambda c: c._last_used)
        for victim in idle[:overflow]:
            _drop(victim)
            await victim.close()

    ch = ChatChannel(provider, conv_id or "")
    _channels[key] = ch
    return ch


async def retire_chat_channels(provider) -> None:
    """Retire every channel of *provider*: idle ones close now, busy ones after their request."""
    for ch in _provider_channels(provider):
        ch._retired = True
        if not ch.busy:
            _drop(ch)
            await ch._teardown()


async def close_chat_channels(provider=None) -> None:
    """Drop every persistent chat channel (app shutdown). Idempotent."""
    for key, ch in list(_channels.items()):
        if provider is not None and ch._provider is not provider:
            continue
        _channels.pop(key, None)
        await ch._teardown()


# ---------------------------------------------------------------------------
# Direct-mode chat entry (provider.chat_stream -> here)
# ---------------------------------------------------------------------------

async def chat_stream_direct_persistent(provider, model: str, messages, websocket,
                                        temperature: float = 0.7, enable_thinking=False,
                                        conv_id: str = None, tools: list = None,
                                        stop_event=None):
    """Direct-mode chat: reuse this conversation's persistent WS when possible.

    Falls back to the one-shot connection (direct_mode.chat_stream_direct_websocket) when
    the persistent path cannot serve - the conversation already has a request in flight,
    or the SERVER refused the persistent connection (profile max_connections, auth) - so
    every case keeps the exact behaviour of the one-shot transport. Error mapping mirrors
    direct_mode (BackendUnavailableError is never flattened).
    """
    from .direct_mode import chat_stream_direct_websocket

    channel = await acquire_chat_channel(provider, conv_id)
    try:
        return await channel.stream(
            model, messages, websocket, temperature=temperature,
            enable_thinking=enable_thinking, tools=tools, stop_event=stop_event,
        )
    except (ChannelBusy, ChannelAuthRejected) as e:
        if isinstance(e, ChannelAuthRejected):
            logger.warning(f"[CLIENT] Persistent chat WS refused by SERVER ({e.response}) "
                           f"- using a one-shot connection")
        return await chat_stream_direct_websocket(
            provider, model, messages, websocket, temperature, enable_thinking,
            conv_id, tools, stop_event,
        )
    except UserCancelled:
        raise
    except NoServerReachable as e:
        raise ServerUnreachableError(
            f"SERVER is not reachable - no configured address answered ({e})") from e
    except BackendUnavailableError:
        raise
    except StreamStalledError:
        # Stream watchdog fired mid-request (the channel already dropped its socket):
        # NOT a connect timeout - keep the typed stall and its honest message.
        raise
    except asyncio.TimeoutError:
        raise ServerUnreachableError("Timeout connecting to Direct WS") from None
    except ConnectionRefusedError as e:
        raise ServerUnreachableError("SERVER is not reachable (connection refused)") from e
    except OSError as e:
        raise ConnectionError("SERVER is not reachable") from e
