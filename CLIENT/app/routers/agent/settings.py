"""Settings endpoints: GET/POST /api/settings (relay toggle + host/port/TLS,
server address(es), runtime-tab fields)."""

from typing import Dict

from fastapi import APIRouter
from fastapi.responses import JSONResponse

import logging

logger = logging.getLogger("COOLEMS")


def register(router: APIRouter, provider, model_name: str, api_timeout: int,
             agent, stop_events) -> None:
    """Attach this endpoint group to *router*."""
    # ===== SETTINGS ENDPOINT =====
    @router.get("/api/settings")
    async def get_settings():
        """Return current client settings from settings.json.

        Returns the stored settings (server_address) plus the live-resolved address
        values so the UI always shows the active one. Used by the Settings modal.
        """
        try:
            from client_config import (_load_settings, COOLEMS_CLIENT_SERVER_ADDRESS,
                               _resolve_client_server_address,
                               get_runtime_settings, CONSENT_KINDS)

            settings = _load_settings()

            # Relay menu: always return the toggle + relay fields so the UI can render them
            # even when never saved (defaults: relay off, empty host/port, no TLS trust).
            settings["use_relay"] = settings.get("use_relay") is True
            settings.setdefault("relay_host", "")
            settings.setdefault("relay_port", "")
            settings["relay_verify_ssl_certs"] = settings.get("relay_verify_ssl_certs") is True
            settings["relay_cert_pin_fingerprint"] = str(settings.get("relay_cert_pin_fingerprint") or "")
            # (2026-12-18 H1) direct-mode certificate pin (opt-in authentication of the LAN link)
            settings["direct_cert_pin_fingerprint"] = str(settings.get("direct_cert_pin_fingerprint") or "")

            # (2026-10-02) Runtime tab: python_exec dialog behavior + auto-approve delay.
            # Read live from settings.json so the UI always shows the current values.
            runtime = get_runtime_settings()
            settings["python_exec_auto_approve"] = runtime["python_exec_auto_approve"]
            settings["python_exec_auto_approve_seconds"] = runtime["python_exec_auto_approve_seconds"]

            # (2026-07-18 unified consent dialog) per-kind auto-approve pairs for every
            # consent card kind except python (which keeps its own historical pair) -
            # fully detached from each other. Driven by client_config.CONSENT_KINDS so a new
            # kind never needs a second hardcoded list here.
            for _kind in CONSENT_KINDS:
                if _kind == "python":
                    continue
                settings[_kind + "_consent_auto_approve"] = runtime["approvals"][_kind]["mode"]
                settings[_kind + "_consent_auto_approve_seconds"] = runtime["approvals"][_kind]["seconds"]
            # (2026-10-03) Runtime tab: image generator - model line + default resolution.
            settings["image_gen_tier"] = runtime["image_gen_tier"]
            settings["image_gen_width"] = runtime["image_gen_width"]
            settings["image_gen_height"] = runtime["image_gen_height"]

            # Runtime tab: the ask_user_question card tint. Always returned,
            # even when never saved, so the colour picker starts from the default green.
            settings["question_dialog_color"] = runtime["question_dialog_color"]

            # Return both values:
            # 1. current_server_address - the value active at startup (module-level cached)
            # 2. resolved_server_address - freshly re-resolved NOW (reflects latest settings.json changes)
            settings["current_server_address"] = COOLEMS_CLIENT_SERVER_ADDRESS
            settings["resolved_server_address"] = _resolve_client_server_address()

            return settings
        except Exception as e:
            logger.warning(f"Failed to load settings: {e}")
            return {"server_address": "", "current_server_address": ""}

    @router.post("/api/settings")
    async def save_settings(data: Dict):
        """Save client settings to settings.json.

        Connection: use_relay (bool toggle), relay_host, relay_port, relay_verify_ssl_certs,
        relay_cert_pin_fingerprint, server_address, server_addresses (ordered failover;
        index 0 tried FIRST).

        Runtime tab: python_exec_auto_approve + _seconds, image_gen_tier, image_gen_width,
        image_gen_height (32..4096, snapped to 32 and clamped to the tier's max_pixels),
        question_dialog_color ("#rrggbb" - the ask_user_question card tint, live as
        --question-accent).

        Address changes apply from the NEXT connection onward."""
        try:
            from client_config import (_load_settings, _save_settings, is_question_dialog_color)

            # Load existing settings and merge with new values
            current = _load_settings()
            # Connection target before this save - a change retires the persistent chat
            # sockets below so the NEXT chat dials the new address / mode.
            _conn_keys = ("use_relay", "relay_host", "relay_port", "relay_verify_ssl_certs",
                          "relay_cert_pin_fingerprint", "direct_cert_pin_fingerprint",
                          "server_address", "server_addresses")
            _conn_before = {k: current.get(k) for k in _conn_keys}

            def _validate_addr(addr):
                """Return an error detail string for a bad address, or None when valid."""
                if ":" not in addr:
                    return "Server address must include port (e.g., 192.168.1.100:8080)"
                host_part = addr.rsplit(":", 1)[0]
                port_part = addr.rsplit(":", 1)[1]
                if not host_part:
                    return "Server address must have a non-empty host/IP (e.g., 192.168.1.100:8080)"
                if not port_part.isdigit():
                    return f"Port '{port_part}' is not a valid number. Must be between 1 and 65535."
                port_num = int(port_part)
                if not (1 <= port_num <= 65535):
                    return f"Port '{port_part}' is out of range. Must be between 1 and 65535."
                return None

            # Relay toggle: the user decides whether this CLIENT dials the relay.
            if "use_relay" in data:
                if not isinstance(data["use_relay"], bool):
                    return JSONResponse(status_code=400, content={"detail": "use_relay must be true or false"})
                current["use_relay"] = data["use_relay"]

            # Relay TLS knobs (fail-closed in the transport: CA verify or pin, else refused).
            if "relay_verify_ssl_certs" in data:
                if not isinstance(data["relay_verify_ssl_certs"], bool):
                    return JSONResponse(status_code=400, content={"detail": "relay_verify_ssl_certs must be true or false"})
                current["relay_verify_ssl_certs"] = data["relay_verify_ssl_certs"]

            if "relay_cert_pin_fingerprint" in data:
                pin = str(data.get("relay_cert_pin_fingerprint") or "").strip()
                if pin and not pin.lower().startswith("sha256/") and not pin.lower().endswith((".pem", ".crt")):
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "relay_cert_pin_fingerprint must be 'sha256/<base64>' or a path to a .pem/.crt file"}
                    )
                current["relay_cert_pin_fingerprint"] = pin

            # (2026-12-18 H1) Direct-mode cert pin: same accepted shapes as the relay pin.
            if "direct_cert_pin_fingerprint" in data:
                pin = str(data.get("direct_cert_pin_fingerprint") or "").strip()
                if pin and not pin.lower().startswith("sha256/") and not pin.lower().endswith((".pem", ".crt")):
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "direct_cert_pin_fingerprint must be 'sha256/<base64>' or a path to a .pem/.crt file"}
                    )
                current["direct_cert_pin_fingerprint"] = pin

            if "relay_host" in data:
                relay_host = str(data.get("relay_host") or "").strip()
                # basic hostname/IP sanity (no whitespace, no path)
                if relay_host and (any(c.isspace() for c in relay_host) or "/" in relay_host):
                    return JSONResponse(status_code=400, content={"detail": f"Invalid relay host {relay_host!r}"})
                current["relay_host"] = relay_host

            # (2026-10-02) Runtime tab fields: python_exec dialog behavior.
            #   python_exec_auto_approve        : "manual" (default, wait for the user) | "auto"
            #   python_exec_auto_approve_seconds: 0..3600 (0 = auto-allow instantly, no dialog)
            if "python_exec_auto_approve" in data:
                mode = str(data["python_exec_auto_approve"]).strip().lower()
                if mode not in ("manual", "auto"):
                    return JSONResponse(status_code=400, content={"detail": "python_exec_auto_approve must be 'manual' or 'auto'"})
                current["python_exec_auto_approve"] = mode

            if "python_exec_auto_approve_seconds" in data:
                _raw = data.get("python_exec_auto_approve_seconds")
                raw_sec = str("" if _raw is None else _raw).strip()
                try:
                    sec = int(raw_sec)
                except (TypeError, ValueError):
                    return JSONResponse(status_code=400, content={"detail": "python_exec_auto_approve_seconds must be a whole number of seconds"})
                if not (0 <= sec <= 3600):
                    return JSONResponse(status_code=400, content={"detail": "python_exec_auto_approve_seconds must be between 0 and 3600"})
                current["python_exec_auto_approve_seconds"] = sec
            # (2026-07-18 unified consent dialog) per-kind auto-approve pairs for every
            # consent card kind - same validation as python_exec, fully detached keys.
            # Driven by client_config.CONSENT_KINDS so a new kind needs no second hardcoded list.
            from client_config import CONSENT_KINDS as _KINDS
            for _kind in _KINDS:
                if _kind == "python":
                    continue  # python keeps its historical python_exec_* pair
                _mode_key = _kind + "_consent_auto_approve"
                _sec_key = _kind + "_consent_auto_approve_seconds"
                if _mode_key in data:
                    _m = str(data[_mode_key]).strip().lower()
                    if _m not in ("manual", "auto"):
                        return JSONResponse(status_code=400, content={"detail": _mode_key + " must be manual or auto"})
                    current[_mode_key] = _m
                if _sec_key in data:
                    _raw_s = data.get(_sec_key)
                    try:
                        _s = int(str("" if _raw_s is None else _raw_s).strip())
                    except (TypeError, ValueError):
                        return JSONResponse(status_code=400, content={"detail": _sec_key + " must be a whole number of seconds"})
                    if not (0 <= _s <= 3600):
                        return JSONResponse(status_code=400, content={"detail": _sec_key + " must be between 0 and 3600"})
                    current[_sec_key] = _s

            # (2026-10-03) Runtime tab field: image generator tier. generate_image reads this
            # LIVE from settings.json on every run, so the pick applies to the very next
            # generation - no restart needed.
            if "image_gen_tier" in data:
                tier = str(data["image_gen_tier"]).strip().lower()
                if tier not in ("auto", "high", "mid", "low"):
                    return JSONResponse(status_code=400, content={"detail": "image_gen_tier must be one of 'auto', 'high', 'mid', 'low'"})
                current["image_gen_tier"] = tier

            # (2026-10-03) Runtime tab fields: default image resolution. generate_image reads
            # these LIVE from settings.json on every run, so a save applies to the very next
            # generation - no restart needed. 32..4096 px per dimension; the worker snaps down
            # to multiples of 32 and clamps to the tier's max_pixels budget anyway.
            for _size_key in ("image_gen_width", "image_gen_height"):
                if _size_key in data:
                    raw_size = str(data.get(_size_key) or "").strip()
                    try:
                        size_val = int(raw_size)
                    except (TypeError, ValueError):
                        return JSONResponse(status_code=400, content={"detail": f"{_size_key} must be a whole number of pixels"})
                    if not (32 <= size_val <= 4096):
                        return JSONResponse(status_code=400, content={"detail": f"{_size_key} must be between 32 and 4096 pixels"})
                    current[_size_key] = size_val

            # Runtime tab field: the ask_user_question card tint. The UI's
            # palette / colour picker writes it here; the frontend applies it live as the
            # CSS variable --question-accent, so a pick recolours every card on screen.
            if "question_dialog_color" in data:
                color = str(data.get("question_dialog_color") or "").strip()
                if not is_question_dialog_color(color):
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "question_dialog_color must be a #rrggbb colour (e.g. #22c55e)"}
                    )
                current["question_dialog_color"] = color.lower()

            if "relay_port" in data:
                raw_port = str(data.get("relay_port") or "").strip()
                if raw_port == "":
                    current["relay_port"] = ""  # empty -> default port at connect time
                elif not raw_port.isdigit() or not (1 <= int(raw_port) <= 65535):
                    return JSONResponse(status_code=400, content={"detail": f"Relay port {raw_port!r} must be a number between 1 and 65535"})
                else:
                    current["relay_port"] = int(raw_port)

            # Relay enabled requires a relay host - fail fast with an actionable message.
            if current.get("use_relay") is True and not str(current.get("relay_host") or "").strip():
                return JSONResponse(status_code=400, content={"detail": "Use relay is enabled but no relay host is saved (IP or domain)"})

            if "server_address" in data:
                addr = str(data["server_address"]).strip()
                # Validate format - should be IP:port or hostname:port
                if addr:
                    err = _validate_addr(addr)
                    if err:
                        return JSONResponse(status_code=400, content={"detail": err})
                current["server_address"] = addr

            if "server_addresses" in data:
                # Ordered failover list - index 0 is tried FIRST (local first), the rest
                # only when the previous address cannot be reached. Empty list clears it.
                raw_list = data.get("server_addresses")
                items = raw_list if isinstance(raw_list, list) else [raw_list]
                cleaned = []
                for item in items:
                    addr = str(item).strip()
                    if not addr:
                        continue
                    err = _validate_addr(addr)
                    if err:
                        return JSONResponse(status_code=400, content={"detail": f"{addr}: {err}"})
                    if addr not in cleaned:
                        cleaned.append(addr)
                current["server_addresses"] = cleaned

            _save_settings(current)

            # Address changes apply from the NEXT connection onward: retire the persistent
            # chat sockets so the next chat dials the new address / connection mode.
            if any(current.get(k) != _conn_before[k] for k in _conn_keys):
                try:
                    await provider.retire_chat_channels()
                except Exception as e:
                    logger.debug(f"Chat channels retire after settings change: {e}")

            logger.info(f"Settings saved: {current}")

            return {"status": "ok", "message": "Settings saved successfully.", **current}
        except Exception as e:
            logger.error(f"Failed to save settings: {e}")
            return JSONResponse(
                status_code=500,
                content={"detail": f"Failed to save settings: {str(e)}"}
            )


    pass  # fallback; every register() above attaches at least one route
