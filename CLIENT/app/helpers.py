"""Small request helpers shared by CLIENT routers.

Client IP extraction for HTTP requests and WebSockets, used to attribute conversations
per machine (conversations.ip_address = the workspace owner).

X-Forwarded-For is honoured ONLY when client_config.TRUST_PROXY_HEADERS is True. The header is
client-controlled and the extracted value is what conversation ownership is keyed on, so
trusting it by default would let any caller claim another machine's identity. Without a
reverse proxy the socket address is the only trustworthy source.

Both helpers must return the SAME identity for the same caller: the HTTP routes stamp the
workspace owner with get_client_ip, and the chat WebSocket gate compares against
get_ws_client_ip - a mismatch would refuse the real owner behind a reverse proxy.
"""

from fastapi import Request, WebSocket

from client_config import TRUST_PROXY_HEADERS


def _forwarded_ip(headers) -> str | None:
    """First hop of X-Forwarded-For when (and only when) the operator trusts the proxy."""
    if TRUST_PROXY_HEADERS:
        forwarded = headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return None


def get_client_ip(request: Request) -> str:
    """Get the client IP for conversation ownership.

    Default: the real socket address. X-Forwarded-For is read only behind an
    operator-controlled reverse proxy (client_config.TRUST_PROXY_HEADERS), where the socket
    address belongs to the proxy and the header is the only usable identity.

    """
    forwarded = _forwarded_ip(request.headers)
    if forwarded:
        return forwarded

    client = request.client
    if client:
        return client.host

    return "unknown"


def get_ws_client_ip(websocket: WebSocket) -> str:
    """Get the client IP of a WebSocket - the SAME rule as get_client_ip."""
    forwarded = _forwarded_ip(websocket.headers)
    if forwarded:
        return forwarded

    if websocket.client:
        return websocket.client.host
    return "unknown"
