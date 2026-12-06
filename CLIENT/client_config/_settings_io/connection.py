"""SERVER address resolution + known-good server memory (sticky failover).

settings.json is the SINGLE SOURCE OF TRUTH for the server address: 'server_addresses'
(ordered list, index 0 tried first) plus 'server_address' (last CONFIRMED-GOOD entry).
No env var overrides, no fallbacks beyond LAN auto-detection on FIRST boot only.
"""

import logging
import socket

from ._base import load_settings, save_settings

#: Port used by the LAN auto-detected default address on first boot.
DEFAULT_PORT: int = 8080


def get_local_lan_ip() -> str:
    """Auto-detect this machine's primary LAN IP ('192.168.x.x'), else 'localhost'.

    UDP socket trick: finds the outgoing interface IP without connecting."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # This doesn't actually send anything - just resolves the local interface
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()

        if ip.startswith("192.168.") or ip.startswith("10.") or ip.startswith("172."):
            return ip
    except Exception:
        pass

    # Fallback: iterate interfaces (more reliable on some systems)
    try:
        import psutil
        for iface, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    ip = addr.address
                    if ip.startswith("192.168.") or ip.startswith("10.") or ip.startswith("172."):
                        return ip
    except Exception:
        pass

    logging.getLogger("COOLEMS").warning(
        "Could not auto-detect LAN IP - falling back to localhost."
    )
    return "localhost"


def normalize_server_addresses(raw) -> list[str]:
    """Normalize raw settings.json address value(s) into an ordered, de-duplicated list."""
    if raw is None:
        return []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out: list[str] = []
    for item in items:
        s = str(item).strip()
        if not s or s.lower() in ("none", "null"):
            continue
        if s not in out:
            out.append(s)
    return out


def get_server_address_list() -> list[str]:
    """Fresh read of the ordered SERVER failover address list from settings.json.

    Index 0 is tried FIRST; "server_addresses" (preferred) wins over a singular
    "server_address" value, which is appended when not already in the list."""
    settings = load_settings()
    addrs = normalize_server_addresses(settings.get("server_addresses"))
    for a in normalize_server_addresses(settings.get("server_address")):
        if a not in addrs:
            addrs.append(a)
    return addrs


def get_good_server() -> str | None:
    """Return the last CONFIRMED-GOOD server address, or None.

    Persisted under 'server_address'. Only trusted when it is still listed in the
    configured 'server_addresses' - a stale value removed by an edit must be ignored."""
    try:
        settings = load_settings()
    except Exception:
        return None
    good = str(settings.get("server_address") or "").strip()
    if not good:
        return None
    if good in normalize_server_addresses(settings.get("server_addresses")):
        return good
    return None


def remember_good_server(addr: str) -> None:
    """Persist *addr* as the known-good server, so a reboot goes straight to it.

    No-op on failure - in-process stickiness still works without the file write."""
    try:
        addr = str(addr).strip()
        if not addr or addr.lower() in ("none", "null"):
            return
        settings = load_settings()
        if str(settings.get("server_address") or "").strip() == addr:
            return  # already recorded - do not rewrite the file every connect
        settings["server_address"] = addr
        save_settings(settings)
        logging.getLogger("COOLEMS").info(f"[CLIENT] Remembered good server address: {addr}")
    except Exception as e:
        logging.getLogger("COOLEMS").debug(f"Could not persist good server address: {e}")


def resolve_client_server_address() -> str:
    """Resolve the PRIMARY server address from settings.json (SINGLE SOURCE OF TRUTH).

    The known-good address when recorded and still listed, else the first entry of
    get_server_address_list. Empty/missing -> auto-detect the LAN IP, write it, return
    it. Called once at import for boot caching and UI display."""
    logger = logging.getLogger("COOLEMS")

    try:
        addrs = get_server_address_list()
        if addrs:
            # Sticky failover: a recorded known-good address that is still in the list
            # becomes the PRIMARY boot/display value.
            good = get_good_server()
            primary = good if good else addrs[0]
            order = f" (failover order: {', '.join(addrs)})" if len(addrs) > 1 else ""
            logger.info(f"Using server address from settings.json: {primary}{order}")
            return primary
    except Exception as e:
        logger.warning(f"Failed to read settings.json: {e}")

    # FIRST BOOT: no saved address -> auto-detect and WRITE it to settings.json immediately
    lan_ip = get_local_lan_ip()
    default_addr = f"{lan_ip}:{DEFAULT_PORT}"

    try:
        new_settings = {"server_address": default_addr}
        try:
            existing = load_settings()
            if existing:
                new_settings.update(existing)
                new_settings["server_address"] = default_addr  # Ensure our value wins
        except Exception:
            pass
        save_settings(new_settings)
        logger.info(
            f"[FIRST BOOT] No server_address in settings.json - auto-detected and saved: {default_addr}"
        )
    except Exception as e:
        logger.warning(f"Could not write default address to settings.json: {e}")

    return default_addr