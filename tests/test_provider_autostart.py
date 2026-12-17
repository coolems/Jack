"""Tests for the Auto start providers supervisor (+ the --auto provisioning steps)."""

import json
import logging
import time

from app.server_ui import provider_configs as pc
from app.server_ui.provider_supervisor import (
    ProviderSupervisor, is_local_provider, restart_delay,
)


class _Proc:
    """Minimal Popen stand-in: poll() returns *code* (None = still running)."""

    def __init__(self, pid, code=None):
        self.pid = pid
        self.code = code

    def poll(self):
        return self.code


def _write_provider(root, name, cfg):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "provider.json").write_text(json.dumps(cfg), encoding="utf-8")


def test_restart_delay_progression():
    assert [restart_delay(n) for n in range(1, 5)] == [10, 30, 50, 70]
    assert restart_delay(0) == 10                # clamped to the first delay
    assert restart_delay(30) == 590              # 10 + 20*29
    assert restart_delay(31) == 600              # 610 -> 10 min cap
    assert restart_delay(999) == 600


def test_is_local_provider():
    assert is_local_provider({"type": "llama", "server": {"host": "127.0.0.1"}})
    assert is_local_provider({"type": "custom", "server": {"host": "localhost"},
                              "launch": {"command": "run.sh"}})
    # remote host / no launcher -> not local (supervisor logs an error and does nothing)
    assert not is_local_provider({"type": "llama", "server": {"host": "10.0.0.5"}})
    assert not is_local_provider({"type": "custom", "server": {"host": "127.0.0.1"},
                                  "launch": {"command": ""}})
    # hosted API entries are never local
    assert not is_local_provider({"type": "deepseek", "server": {"host": "127.0.0.1"}})


def test_supervisor_starts_missing_and_restarts_with_delay(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "get_providers_dir", lambda: str(tmp_path))
    monkeypatch.setattr(pc, "_PROCS", {})
    monkeypatch.setattr("app.server_ui.provider_supervisor._port_open", lambda h, p: False)
    _write_provider(tmp_path, "llama", {
        "name": "llama", "type": "llama", "auto_start": True, "enabled": True,
        "server": {"host": "127.0.0.1", "port": 5000},
        "model": {"path": "", "filename": ""}, "launch": {}})

    procs = []

    def fake_start(name, cfg):
        p = _Proc(1000 + len(procs))
        procs.append(p)
        pc._PROCS[name] = p
        return p

    monkeypatch.setattr(pc, "start_provider_process", fake_start)

    sup = ProviderSupervisor()
    sup._tick()
    st = sup.snapshot()["llama"]
    assert st["state"] == "running" and st["pid"] == 1000
    assert len(procs) == 1

    # the process closes -> output is drained, restart scheduled after the first delay (10 s)
    procs[0].code = 1
    sup._tick()
    st = sup.snapshot()["llama"]
    assert st["state"] == "restarting" and st["restarts"] == 1 and st["attempts"] == 1
    assert st["last_exit"]["code"] == 1
    assert st["next_restart_at"] is not None and 0 < st["restart_in"] <= 10
    assert len(procs) == 1                       # not restarted before the delay elapsed

    # after the delay the supervisor starts it again; a second exit waits 30 s
    sup._states["llama"]["next_restart_at"] = time.time() - 1
    sup._tick()
    assert len(procs) == 2
    assert sup.snapshot()["llama"]["state"] == "running"
    procs[1].code = 2
    sup._tick()
    st = sup.snapshot()["llama"]
    assert st["restarts"] == 2 and st["attempts"] == 2
    assert 10 < st["restart_in"] <= 30


def test_port_open_probes_loopback_for_wildcard_bind(monkeypatch):
    from app.server_ui import provider_supervisor as ps

    dialed = []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_create(address, timeout=None):
        dialed.append(address)
        if address[0] == "0.0.0.0":          # Windows: not dialable -> WinError 10049
            raise OSError(10049, "The requested address is not valid in its context")
        return _Conn()

    monkeypatch.setattr(ps.socket, "create_connection", fake_create)
    assert ps._port_open("0.0.0.0", 8082) is True
    assert dialed == [("127.0.0.1", 8082)]
    dialed.clear()
    assert ps._port_open("localhost", 8082) is True
    assert dialed == [("127.0.0.1", 8082)]
    assert ps._probe_hosts("::") == ("::1", "127.0.0.1")
    assert ps._probe_hosts("10.0.0.7") == ("10.0.0.7",)


def test_supervisor_adopts_external_provider_on_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "get_providers_dir", lambda: str(tmp_path))
    monkeypatch.setattr(pc, "_PROCS", {})
    _write_provider(tmp_path, "basalt", {
        "name": "basalt", "type": "basalt", "auto_start": True, "enabled": True,
        "server": {"host": "0.0.0.0", "port": 8082}, "launch": {}})
    monkeypatch.setattr("app.server_ui.provider_supervisor._port_open", lambda h, p: True)
    called = []
    monkeypatch.setattr(pc, "start_provider_process", lambda *a, **k: called.append(a))

    sup = ProviderSupervisor()
    sup._tick()
    st = sup.snapshot()["basalt"]
    assert called == []                          # engine already running -> never started again
    assert st["state"] == "external" and st["pid"] is None
    assert st["restarts"] == 0 and st["attempts"] == 0 and st["next_restart_at"] is None


def test_supervisor_attaches_external_when_port_already_in_use(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(pc, "get_providers_dir", lambda: str(tmp_path))
    monkeypatch.setattr(pc, "_PROCS", {})
    log = tmp_path / "basalt.log"
    log.write_text("", encoding="utf-8")
    monkeypatch.setattr(pc, "provider_log_path", lambda name: str(log))
    _write_provider(tmp_path, "basalt", {
        "name": "basalt", "type": "basalt", "auto_start": True, "enabled": True,
        "server": {"host": "127.0.0.1", "port": 8082}, "launch": {}})

    open_port = {"open": False}
    monkeypatch.setattr("app.server_ui.provider_supervisor._port_open",
                        lambda h, p: open_port["open"])
    procs = []

    def fake_start(name, cfg):
        pr = _Proc(2000)
        procs.append(pr)
        pc._PROCS[name] = pr
        return pr

    monkeypatch.setattr(pc, "start_provider_process", fake_start)

    sup = ProviderSupervisor()
    sup._tick()                                  # nothing on the port -> starts the provider
    assert len(procs) == 1 and sup.snapshot()["basalt"]["state"] == "running"

    # the spawned process exits because another instance grabbed the port meanwhile
    log.write_text("[server] error: port 8082 is in use (--port N)\n", encoding="utf-8")
    open_port["open"] = True
    procs[0].code = 2
    with caplog.at_level(logging.INFO, logger="COOLEMS.ProviderSupervisor"):
        sup._tick()
    st = sup.snapshot()["basalt"]
    assert st["state"] == "external" and st["restarts"] == 0 and st["attempts"] == 0
    assert st["next_restart_at"] is None
    assert "attached as external" in caplog.text
    sup._tick()                                  # stays external, no new spawn
    assert len(procs) == 1


def test_supervisor_skips_non_local_provider(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(pc, "get_providers_dir", lambda: str(tmp_path))
    monkeypatch.setattr(pc, "_PROCS", {})
    _write_provider(tmp_path, "remote", {
        "name": "remote", "type": "llama", "auto_start": True,
        "server": {"host": "10.0.0.5", "port": 5000}})
    called = []
    monkeypatch.setattr(pc, "start_provider_process", lambda *a, **k: called.append(a))

    sup = ProviderSupervisor()
    with caplog.at_level(logging.ERROR, logger="COOLEMS.ProviderSupervisor"):
        sup._tick()
    assert called == [] and sup.snapshot() == {}
    assert "not local" in caplog.text


def test_supervisor_ignores_auto_start_off(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "get_providers_dir", lambda: str(tmp_path))
    monkeypatch.setattr(pc, "_PROCS", {})
    _write_provider(tmp_path, "llama", {
        "name": "llama", "type": "llama", "auto_start": False,
        "server": {"host": "127.0.0.1", "port": 5000}})
    called = []
    monkeypatch.setattr(pc, "start_provider_process", lambda *a, **k: called.append(a))
    sup = ProviderSupervisor()
    sup._tick()
    assert called == [] and sup.snapshot() == {}


def test_auto_setup_downloads_missing_and_wires(tmp_path, monkeypatch):
    from utils.init_setup import auto, steps as st

    hw = {"arch": "other", "vram_mb": 8192, "ram": {"total_mb": 32768}, "gpu_name": "GPU"}
    monkeypatch.setattr(st, "hardware_status", lambda: hw)
    monkeypatch.setattr(st, "has_llama_binary", lambda: True)
    monkeypatch.setattr(st, "local_models", lambda: [])
    monkeypatch.setattr(auto, "_basalt_present", lambda: False)
    monkeypatch.setattr(auto, "_mmproj_present", lambda label: True)
    monkeypatch.setattr(st, "ocr_selection_info", lambda *a, **k: {
        "label": "GLM-OCR Q8_0", "folder": str(tmp_path / "glm_ocr"), "downloads": []})
    monkeypatch.setattr(auto, "_ocr_present", lambda sel: True)
    monkeypatch.setattr(auto, "_admin_key", lambda: "")
    monkeypatch.setattr(auto, "_profiles_ok", lambda: False)
    monkeypatch.setattr(auto, "_license_present", lambda: False)
    autostart_calls = []
    monkeypatch.setattr(auto, "_enable_provider_autostart",
                        lambda sels: (autostart_calls.append(list(sels)),
                                      [s["provider"] for s in sels])[1])

    calls = []
    monkeypatch.setattr(st, "run_model_step",
                        lambda label, progress=None: calls.append(("model", label)))
    monkeypatch.setattr(st, "run_mmproj_step",
                        lambda label, progress=None: calls.append(("mmproj", label)))
    monkeypatch.setattr(st, "run_providers_step",
                        lambda arch, model_path="", quant_label="", progress=None, selections=None:
                        (calls.append(("providers", arch)), {"created": ["llama", "strata"]})[1])
    wire_ctx = {}
    monkeypatch.setattr(st, "run_wire_step", lambda ctx: (wire_ctx.update(ctx), {"ok": True})[1])
    lic = []
    monkeypatch.setattr("utils.init_setup.licensing.save_choice",
                        lambda choice, **k: lic.append(choice))

    res = auto.run_auto_setup()
    assert ("model", res["model"]) in calls
    assert any(c[0] == "providers" for c in calls)
    assert "llama.cpp binaries" in res["kept"] and "OCR model" in res["kept"]
    assert "credentials & profiles" in res["actions"]
    assert len(wire_ctx["api_key"]) == 64 and wire_ctx["email"] == "admin@localhost"
    assert lic == ["private"]
    # the selected provider gets auto_start -> the supervisor brings it up on boot
    assert autostart_calls and autostart_calls[0]
    assert "auto-start provider" in " ".join(res["actions"])
    assert res["admin_email"] == "admin@localhost" and res["admin_api_key"] == wire_ctx["api_key"]


def test_auto_setup_keeps_existing_setup(monkeypatch, tmp_path):
    from utils.init_setup import auto, steps as st

    hw = {"arch": "other", "vram_mb": 8192, "ram": {"total_mb": 32768}, "gpu_name": "GPU"}
    monkeypatch.setattr(st, "hardware_status", lambda: hw)
    monkeypatch.setattr(st, "has_llama_binary", lambda: True)
    monkeypatch.setattr(st, "local_models", lambda: ["Qwen3.8-27B-UD-Q6_K_L.gguf"])
    monkeypatch.setattr(auto, "_basalt_present", lambda: False)
    monkeypatch.setattr(auto, "_mmproj_present", lambda label: True)
    monkeypatch.setattr(auto, "_ocr_present", lambda sel: True)
    monkeypatch.setattr(auto, "_admin_key", lambda: "k" * 64)
    monkeypatch.setattr(auto, "_profiles_ok", lambda: True)
    monkeypatch.setattr(auto, "_license_present", lambda: True)
    monkeypatch.setattr(auto, "_enable_provider_autostart", lambda sels: [])

    called = []
    for fn in ("run_model_step", "run_mmproj_step", "run_llama_step", "run_wire_step"):
        monkeypatch.setattr(st, fn, lambda *a, _f=fn, **k: called.append(_f))
    # run_providers_step is always called (idempotent); no new configs may be created
    monkeypatch.setattr(st, "run_providers_step", lambda *a, **k: {"created": []})

    res = auto.run_auto_setup()
    assert res["actions"] == []
    assert called == []
    assert "model" in res["kept"] and "provider configs" in res["kept"]


def test_auto_installs_basalt_engine_for_blackwell(tmp_path, monkeypatch):
    from utils.init_setup import auto, steps as st

    hw = {"arch": "blackwell", "vram_mb": 32 * 1024, "ram": {"total_mb": 64 * 1024},
          "gpu_name": "RTX 5090"}
    monkeypatch.setattr(st, "hardware_status", lambda: hw)
    monkeypatch.setattr(st, "has_basalt_binary", lambda: False)
    monkeypatch.setattr(st, "has_llama_binary", lambda: False)
    monkeypatch.setattr(st, "local_models", lambda: [])
    monkeypatch.setattr(auto, "_basalt_present", lambda: False)
    monkeypatch.setattr(auto, "_mmproj_present", lambda label: True)
    monkeypatch.setattr(st, "ocr_selection_info", lambda *a, **k: {
        "label": "GLM-OCR Q8_0", "folder": str(tmp_path / "glm_ocr"), "downloads": []})
    monkeypatch.setattr(auto, "_ocr_present", lambda sel: True)
    monkeypatch.setattr(auto, "_admin_key", lambda: "k" * 64)
    monkeypatch.setattr(auto, "_profiles_ok", lambda: True)
    monkeypatch.setattr(auto, "_license_present", lambda: True)
    monkeypatch.setattr(auto, "_enable_provider_autostart", lambda sels: [])

    called = []
    monkeypatch.setattr(st, "run_basalt_engine_step",
                        lambda progress=None: called.append("basalt_engine"))
    monkeypatch.setattr(st, "run_llama_step",
                        lambda *a, **k: called.append("llama"))
    monkeypatch.setattr(st, "run_basalt_model_step",
                        lambda filename, progress=None: called.append(("basalt", filename)))
    monkeypatch.setattr(st, "run_providers_step", lambda *a, **k: {"created": []})
    monkeypatch.setattr(st, "run_wire_step", lambda ctx: {"ok": True})

    res = auto.run_auto_setup()
    assert "basalt_engine" in called and "llama" not in called
    assert ("basalt", "Qwen4-35B-A3B-NVFP4.basalt") in called
    assert "Basalt engine" in res["actions"]


def test_auto_enables_provider_autostart(tmp_path, monkeypatch):
    from utils.init_setup import auto, paths as ipaths

    monkeypatch.setattr(ipaths, "read_providers_dir", lambda: str(tmp_path))
    _write_provider(tmp_path, "llama", {
        "name": "llama", "type": "llama", "auto_start": False,
        "server": {"host": "127.0.0.1", "port": 5000}})

    assert auto._enable_provider_autostart([{"provider": "llama"}]) == ["llama"]
    saved = json.loads((tmp_path / "llama" / "provider.json").read_text(encoding="utf-8"))
    assert saved["auto_start"] is True and saved["name"] == "llama"
    # idempotent + unknown provider / missing config is skipped quietly
    assert auto._enable_provider_autostart([{"provider": "llama"}, {"provider": "nope"}]) == []


def test_auto_admin_key_and_profiles_wired_checks(tmp_path, monkeypatch):
    from utils.init_setup import auto, steps as st, paths as ipaths

    keys = tmp_path / ".api_keys.json"
    monkeypatch.setattr(st, "API_KEYS_FILE", str(keys))
    monkeypatch.setattr(ipaths, "ROOT", str(tmp_path))

    keys.write_text(json.dumps([{"key": "u" * 64, "role": "user", "is_active": True}]),
                    encoding="utf-8")
    assert auto._admin_key() == ""                 # a user key is not an admin key
    keys.write_text(json.dumps([{"key": "PASTE_YOUR_API_KEY_HERE", "role": "admin"},
                                {"key": "a" * 64, "role": "admin", "is_active": True}]),
                    encoding="utf-8")
    assert auto._admin_key() == "a" * 64

    cfg = tmp_path / "config"
    cfg.mkdir()
    prof = cfg / "profiles.json"
    prof.write_text(json.dumps({"admin": {"ocr_model": "C:\\PATH\\TO\\OCR\\MODEL\\FOLDER"},
                                "user": {"allowed_models": ["YOUR-MODEL-FILE.gguf"]}}),
                    encoding="utf-8")
    assert auto._profiles_ok() is False            # shipped placeholders = not wired yet
    prof.write_text(json.dumps({"admin": {"ocr_model": "D:\\models\\glm_ocr", "allowed_models": None},
                                "user": {"allowed_models": ["Qwen3.8-27B-UD-Q6_K_L.gguf"]}}),
                    encoding="utf-8")
    assert auto._profiles_ok() is True
