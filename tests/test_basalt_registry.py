"""Tests for the basalt backend in the local/dynamic fleet registry.

Basalt endpoints come from the provider configs (<providers>/<name>/provider.json with
type = "basalt"); the registry attaches to them (the provider supervisor owns the process).
"""

import json

from config import config as cfgmod


def _providers(tmp_path, configs: dict) -> str:
    root = tmp_path / "providers"
    for name, cfg in configs.items():
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "provider.json").write_text(json.dumps(cfg), encoding="utf-8")
    return str(root)


def _basalt_cfg(port=8082, enabled=True, name="basalt"):
    return {"name": name, "type": "basalt", "enabled": enabled,
            "server": {"host": "127.0.0.1", "port": port},
            "model": {"path": "models", "filename": "Qwen4-35B-A3B-NVFP4.basalt"}}


def test_basalt_loader_reads_provider_configs(tmp_path, monkeypatch):
    root = _providers(tmp_path, {
        "basalt": _basalt_cfg(),
        "llama": {"name": "llama", "type": "llama", "enabled": True,
                  "server": {"host": "127.0.0.1", "port": 5000}},
        "off": _basalt_cfg(port=8092, enabled=False, name="off"),
        "bad": {"name": "bad", "type": "basalt", "enabled": True,
                "server": {"host": "127.0.0.1", "port": "x"}},
    })
    local = tmp_path / "local_servers.json"
    local.write_text(json.dumps([
        {"name": "basalt", "host": "127.0.0.1", "port": 8082, "description": "basalt",
         "concurrency": 2, "api_key": "k"},
    ]), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "_providers_dir_path", lambda: root)
    monkeypatch.setattr(cfgmod, "LOCAL_SERVERS_FILE", str(local))

    inst = cfgmod.get_basalt_server_instances()
    assert len(inst) == 1                       # only the enabled, valid basalt provider
    b = inst[0]
    assert b.kind == "basalt" and b.is_spawnable is False
    assert (b.host, b.port) == ("127.0.0.1", 8082)
    assert b.concurrency == 2 and b.api_key == "k"     # tuning from local_servers.json

    monkeypatch.setattr(cfgmod, "_providers_dir_path", lambda: str(tmp_path / "nope"))
    assert cfgmod.get_basalt_server_instances() == []


def test_registry_local_includes_basalt_provider(tmp_path, monkeypatch):
    from app.providers.llama.registry import LlmBackendRegistry

    root = _providers(tmp_path, {"basalt": _basalt_cfg()})
    path = tmp_path / "local_servers.json"
    path.write_text(json.dumps([
        {"name": "a", "host": "127.0.0.1", "port": 5000, "description": "llama"},
        {"name": "basalt", "host": "127.0.0.1", "port": 8082, "description": "basalt"},
    ]), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "_providers_dir_path", lambda: root)
    monkeypatch.setattr(cfgmod, "LOCAL_SERVERS_FILE", str(path))

    reg = LlmBackendRegistry.from_config(kind="local")
    by_port = {b.instance.port: b for b in reg.backends.values()}
    assert sorted(by_port) == [5000, 8082]
    assert by_port[5000].kind == "llama" and by_port[5000].spawnable is True
    # the basalt endpoint keeps its own kind and is attach-only (the supervisor owns it)
    assert by_port[8082].kind == "basalt" and by_port[8082].spawnable is False

    dyn = LlmBackendRegistry.from_config(kind="dynamic")
    dby = {b.instance.port: b for b in dyn.backends.values() if b.kind == "basalt"}
    assert sorted(dby) == [8082]

    only = LlmBackendRegistry.from_config(kind="basalt")
    assert [b.instance.port for b in only.backends.values()] == [8082]
    assert only.registry_title().startswith("BASALT")
    assert only.backend_noun() == "Basalt endpoint"
