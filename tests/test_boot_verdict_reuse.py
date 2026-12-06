"""Unit tests for the serving-loop boot-verdict reuse (fast-boot hand-off fix).

Covers LlmBackendRegistry.probe_all(reuse_boot=True):
  * fresh boot verdicts skip the network probe entirely (DOWN nodes included),
  * stale / missing verdicts fall back to real probes,
  * verdicts are cleared after consumption so steady-state polling never trusts them.
No network access: _probe_one is stubbed per test.
"""
import asyncio
import time

from app.providers.llama.backend_registry import LlmBackendRegistry


class _FakeInstance:
    """Minimal stand-in for config.LlamaServerInstance."""

    def __init__(self, name, host, port, kind="strata"):
        self.name = name
        self.host = host
        self.port = port
        self.kind = kind
        self.concurrency = None
        self.thinking = None
        self.api_key = None
        self.ctx_per_slot = None
        self.model_id = None
        self.api_url = f"http://{host}:{port}"


def _make_registry(n_down=2, n_up=1):
    instances = []
    for i in range(n_down):
        instances.append(_FakeInstance(f"down{i}", "192.168.99.%d" % (i + 1), 5000))
    for i in range(n_up):
        instances.append(_FakeInstance(f"up{i}", "127.0.0.1", 8000 + i))
    return LlmBackendRegistry(instances, spawn_enabled=False)


def _run(coro):
    return asyncio.run(coro)


def test_reuse_boot_skips_network_for_fresh_verdicts():
    reg = _make_registry()
    # Simulate start_all()'s recorded verdicts: down nodes False, up node True.
    now = time.monotonic()
    for b in reg.backends.values():
        reg._boot_verdicts[b.key] = (now, b.instance.name.startswith("up"))

    probed = []

    async def fake_probe(backend):
        probed.append(backend.label)
        return True

    reg._probe_one = fake_probe
    results = _run(reg.probe_all(reuse_boot=True))

    assert probed == [], "no target may hit the network when a fresh verdict exists"
    assert len(results) == len(reg.backends)
    # Every result carries its own verdict - down nodes False, up node True.
    assert all(isinstance(ok, bool) for _, ok in results)
    by_name = {b.instance.name: ok for b, ok in results}
    assert by_name["up0"] is True and by_name["down0"] is False and by_name["down1"] is False
    # Verdicts must be spent after consumption.
    assert reg._boot_verdicts == {}, "verdict cache must be cleared after reuse"


def test_stale_verdict_falls_back_to_real_probe():
    reg = _make_registry(n_down=1, n_up=1)
    old = time.monotonic() - (reg.BOOT_VERDICT_TTL_SEC + 5)
    for b in reg.backends.values():
        reg._boot_verdicts[b.key] = (old, True)

    probed = []

    async def fake_probe(backend):
        probed.append(backend.label)
        return backend.instance.name.startswith("up")

    reg._probe_one = fake_probe
    results = _run(reg.probe_all(reuse_boot=True))

    assert len(probed) == len(reg.backends), "stale verdicts must trigger real probes"
    assert len(results) == len(reg.backends)


def test_no_reuse_flag_always_probes_and_clears():
    reg = _make_registry()
    reg._boot_verdicts[(("127.0.0.1", 8000, None))] = (time.monotonic(), True)

    probed = []

    async def fake_probe(backend):
        probed.append(backend.label)
        return False

    reg._probe_one = fake_probe
    _run(reg.probe_all())  # default reuse_boot=False -> poller behavior unchanged

    assert len(probed) == len(reg.backends)
    assert reg._boot_verdicts == {}


def test_missing_verdict_probes_even_with_reuse_on():
    reg = _make_registry()
    # No verdicts recorded at all (e.g. start_all never ran).

    probed = []

    async def fake_probe(backend):
        probed.append(backend.label)
        return False

    reg._probe_one = fake_probe
    _run(reg.probe_all(reuse_boot=True))

    assert len(probed) == len(reg.backends)