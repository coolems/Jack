"""ServerRuntime - the SERVER's provider + relay lifecycle inside the UI process.

The UI process (desktop.py) starts the FastAPI admin app in-process and this runtime
starts the actual relay/provider on the same event loop:

    state: stopped -> starting -> running -> stopping -> stopped
                                          \\-> error (error text kept in .error)

start() boots the provider exactly like code.py's headless path did
(init_provider_and_app -> license task -> provider.start_all_servers) as a background
task, so the UI stays responsive while the model loads. stop() cancels that task and
lets provider.stop_all_servers() shut everything down.
"""

import asyncio
import logging
import time

logger = logging.getLogger("COOLEMS.ServerUI.Runtime")


class ServerRuntime:
    def __init__(self):
        self._task = None
        self._provider = None
        self._license_task = None
        self.state = "stopped"
        self.error = ""
        self.started_at = None

    # ------------------------------------------------------------------ snapshot

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    def snapshot(self) -> dict:
        import config as cfg
        return {
            "state": self.state,
            "error": self.error,
            "started_at": self.started_at,
            "backend": cfg.normalize_server_backend(getattr(cfg, "SERVER_BACKEND", "local")),
            "ws_host": getattr(cfg, "COOLEMS_SERVER_HOST", "0.0.0.0"),
            "ws_port": getattr(cfg, "COOLEMS_DIRECT_WS_PORT", 8080),
            "use_web_server": getattr(cfg, "USE_WEB_SERVER", None),
        }

    # ------------------------------------------------------------------ start / stop

    async def start(self) -> dict:
        if self.active:
            return {"ok": False, "state": self.state, "detail": "already running"}
        self.state = "starting"
        self.error = ""
        self.started_at = None
        self._task = asyncio.create_task(self._run(), name="coolems-server-runtime")
        return {"ok": True, "state": self.state}

    async def restart(self) -> dict:
        """Stop whatever runs now (even if stuck) and boot it again."""
        await self.stop()
        return await self.start()

    async def stop(self) -> dict:
        task = self._task
        if task is None or task.done():
            self._task = None
            self.state = "stopped"
            return {"ok": True, "state": self.state}
        self.state = "stopping"
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=30.0)
        except asyncio.CancelledError:
            pass
        except asyncio.TimeoutError:
            logger.warning("[RUNTIME] shutdown timed out after 30s - state reset")
        except Exception as e:  # noqa: BLE001 - stop must never raise to the endpoint
            logger.warning("[RUNTIME] stop error (ignored): %s", e)
        self._task = None
        self.state = "stopped"
        return {"ok": True, "state": self.state}

    async def _run(self) -> None:
        provider = None
        try:
            from app.initialization import init_provider_and_app, resolve_provider_and_url
            provider_name, api_url = resolve_provider_and_url(cli_provider="coolems_server")
            provider, _, _, _ = await init_provider_and_app(provider_name, api_url)
            self._provider = provider
            from app import license_server
            self._license_task = license_server.start_license_task()
            self.state = "running"
            self.started_at = time.time()
            await provider.start_all_servers()
            # start_all_servers() returns when shut down (cancel or a dead task)
            if self.state not in ("stopping", "error"):
                self.state = "stopped"
        except asyncio.CancelledError:
            logger.info("[RUNTIME] start cancelled (shutdown)")
            raise
        except Exception as e:  # noqa: BLE001 - surfaced to the UI
            self.error = f"{type(e).__name__}: {e}"
            self.state = "error"
            logger.exception("[RUNTIME] server failed: %s", e)
        finally:
            lt = self._license_task
            self._license_task = None
            if lt is not None and not lt.done():
                lt.cancel()
            if provider is not None:
                try:
                    await provider.stop_all_servers()
                except Exception as e:  # noqa: BLE001 - cleanup must not mask the cause
                    logger.warning("[RUNTIME] stop_all_servers failed: %s", e)
            self._provider = None
