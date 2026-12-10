"""SSE line iterator with a per-chunk silence watchdog.

Raises after timeout_sec of silence so the caller fails fast and can auto-restart a local
node (remote / attached nodes are only marked unhealthy, never killed from the brain).
"""
import asyncio
import logging
import time

from config import LLAMA_AUTO_RESTART_ON_STALL

logger = logging.getLogger("COOLEMS.Provider.Llama.Streaming")


async def _iter_sse_with_stall(aiter, timeout_sec: int, conv_id: str, api_url: str):
    """Wrap the SSE line iterator with a per-chunk silence watchdog.

    A server that accepts the request and then sends nothing would otherwise hang with no
    log and no result: this raises after timeout_sec of silence so the caller fails fast and
    can auto-restart. Yields SSE lines exactly as aiter_lines() would.
    """
    chunks = 0
    while True:
        t0 = time.time()
        try:
            item = await asyncio.wait_for(aiter.__anext__(), timeout=timeout_sec)
        except StopAsyncIteration:
            return
        except (TimeoutError, asyncio.TimeoutError):
            logger.error(
                f"[STREAM-STALL] llama-server sent NO SSE chunk for {timeout_sec}s "
                f"(chunks so far: {chunks}, conv={conv_id}). GPU idle / server frozen - aborting request."
            )
            restarted = False
            if LLAMA_AUTO_RESTART_ON_STALL:
                from ..backend_registry import get_registry

                _reg = get_registry()
                _backend = _reg.get_for_api_url(api_url) if _reg is not None else None
                if _backend is not None and not _backend.local:
                    # NEVER kill/spawn a remote node from the brain (the old code used
                    # LLAMA_SERVER_PORT here, i.e. it killed the brain's own llama and
                    # spawned a rogue local one on a remote stall).
                    _backend.mark_unhealthy("stream stalled; remote node is not auto-restarted")
                    logger.error(
                        "[STREAM-STALL] %s is REMOTE - not killing/restarting it from the brain. "
                        "Check that node's machine (llama-node log).", _backend.label,
                    )
                elif _backend is not None and not _backend.spawned_by_us:
                    # (2026-10-25) ATTACHED local node we did NOT spawn (admin launcher /
                    # manual): same rule as remote - the brain never kills it. Mark unhealthy;
                    # an admin restarts it via utils/start_llama_node/ZZZ_LLAMA_NODE.bat.
                    _backend.mark_unhealthy("stream stalled; attached node is not auto-restarted")
                    logger.error(
                        "[STREAM-STALL] %s is an ATTACHED local node (not spawned by the SERVER) "
                        "- not killing/restarting it from the brain.", _backend.label,
                    )
                else:
                    from ..server import (
                        _kill_orphaned_process,
                        _kill_llama_server_by_port,
                        wait_for_port_free_async,
                        start_server as _restart,
                    )
                    from config import LLAMA_SERVER_PORT

                    _port = _backend.instance.port if _backend is not None else LLAMA_SERVER_PORT
                    _host = _backend.instance.host if _backend is not None else None
                    _conc = ((_backend.configured_capacity or _backend.capacity)
                             if _backend is not None else 1)
                    _key = _backend.key if _backend is not None else None
                    logger.error("[STREAM-STALL] Auto-restart enabled - restarting local node on "
                                 "port %d...", _port)
                    try:
                        # (2026-09 threadless fix) await on THIS loop; only OS leaves
                        # (terminate/wait, netstat/taskkill) run via asyncio.to_thread.
                        _lock = _backend.restart_lock if _backend is not None else None
                        if _lock is not None:
                            await _lock.acquire()
                        try:
                            await asyncio.to_thread(_kill_orphaned_process, _key)
                            await asyncio.to_thread(_kill_llama_server_by_port, _port)
                            if await wait_for_port_free_async(_port):
                                restarted = await _restart(
                                    api_url, host=_host, port=_port, concurrency=_conc,
                                )
                        finally:
                            if _lock is not None:
                                _lock.release()
                    except Exception as restart_err:
                        logger.error(f"[STREAM-STALL] Auto-restart failed: {restart_err}")
            raise RuntimeError(
                f"llama.cpp stream stalled: no SSE chunk for {timeout_sec}s after {chunks} "
                f"chunk(s). Server auto-restarted={restarted}"
            )

        elapsed = time.time() - t0
        if chunks == 0:
            logger.info(f"[STREAM] First SSE chunk received after {elapsed:.2f}s (conv={conv_id})")
        elif elapsed > 15:
            logger.warning(f"[STREAM] Slow gap between chunks: {elapsed:.1f}s (chunk #{chunks}, conv={conv_id})")
        chunks += 1

        try:
            yield item
        except GeneratorExit:
            # Consumer stopped reading (stop_event / break) - close quietly
            return


