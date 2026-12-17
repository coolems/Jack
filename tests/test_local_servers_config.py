"""Tests for the unified local_servers.json loaders + the hardware/model catalog."""

import json

from config import config as cfgmod
from utils.init_setup import catalog
from utils.init_setup.gpu import is_blackwell


def test_local_servers_feeds_llama_and_strata(tmp_path, monkeypatch):
    path = tmp_path / "local_servers.json"
    path.write_text(json.dumps([
        {"name": "a", "host": "127.0.0.1", "port": 5000, "description": "anything info-only"},
        {"name": "b", "host": "127.0.0.1", "port": 8081, "description": "strata", "api_key": "k",
         "concurrency": 2},
    ]), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "LOCAL_SERVERS_FILE", str(path))
    llama = cfgmod.get_llama_server_instances()
    assert [(i.host, i.port) for i in llama] == [("127.0.0.1", 5000), ("127.0.0.1", 8081)]
    strata = cfgmod.get_strata_server_instances()
    assert [(i.host, i.port) for i in strata] == [("127.0.0.1", 5000), ("127.0.0.1", 8081)]
    assert strata[1].api_key == "k"
    assert strata[1].concurrency == 2


def test_empty_local_servers_falls_back_to_legacy_file(tmp_path, monkeypatch):
    local = tmp_path / "local_servers.json"
    local.write_text("[]", encoding="utf-8")
    legacy = tmp_path / "llama_servers.json"
    legacy.write_text(json.dumps([{"name": "l", "host": "127.0.0.1", "port": 5099}]),
                      encoding="utf-8")
    monkeypatch.setattr(cfgmod, "LOCAL_SERVERS_FILE", str(local))
    monkeypatch.setattr(cfgmod, "LLAMA_SERVERS_FILE", str(legacy))
    inst = cfgmod.get_llama_server_instances()
    assert [(i.host, i.port) for i in inst] == [("127.0.0.1", 5099)]


def test_normalize_server_backend_aliases():
    from config import normalize_server_backend
    assert normalize_server_backend("llama") == "local"
    assert normalize_server_backend("strata") == "local"
    assert normalize_server_backend("LOCAL") == "local"
    assert normalize_server_backend("dynamic") == "dynamic"
    assert normalize_server_backend("nope") == "nope"


def test_registry_kind_local_merges_local_endpoints(tmp_path, monkeypatch):
    from app.providers.llama.registry import LlmBackendRegistry
    path = tmp_path / "local_servers.json"
    path.write_text(json.dumps([
        {"name": "a", "host": "127.0.0.1", "port": 5000, "description": "llama"},
        {"name": "b", "host": "192.168.1.20", "port": 8081, "description": "strata"},
    ]), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "LOCAL_SERVERS_FILE", str(path))
    reg = LlmBackendRegistry.from_config(kind="local")
    assert reg.kind == "local"
    assert sorted((b.instance.port) for b in reg.backends.values()) == [5000, 8081]
    # loopback llama entry is spawnable, the remote one is attach-only
    by_port = {b.instance.port: b for b in reg.backends.values()}
    assert by_port[5000].spawnable is True
    assert by_port[8081].spawnable is False


def test_blackwell_detection():
    assert is_blackwell("NVIDIA GeForce RTX 5090", "12.0") is True
    assert is_blackwell("NVIDIA B200", None) is True
    assert is_blackwell("NVIDIA GeForce RTX 4090", "8.9") is False
    assert is_blackwell("NVIDIA GeForce RTX 4090", None) is False


def test_best_quant_tracks_hardware():
    vram, ram = 24 * 1024, 64 * 1024
    best = catalog.best_quant_for(vram, ram)
    rows = catalog.unsloth_rows(vram, ram)
    expected = max((r for r in rows if r["in_vram"]), key=lambda r: r["size_bytes"])
    assert best["label"] == expected["label"]
    assert best["in_vram"] is True and best["reason"]

    nothing = catalog.best_quant_for(0, 0)          # no GPU / no RAM budget -> smallest
    assert nothing["label"] == "IQ1_M"
    assert nothing["fits"] is False

    huge = catalog.best_quant_for(96 * 1024, 128 * 1024)
    assert huge["label"] == "Q8_0"                  # largest quant in the menu fits VRAM


def test_catalog_providers_and_tables():
    other = catalog.model_catalog("other", 24576, 65536)
    assert other["providers"] == ["llama", "strata"]
    assert other["basalt"] == []
    assert other["gguf"] and any(r["fits"] for r in other["gguf"])
    assert other["recommended"]["kind"] == "gguf"
    assert other["gguf"][0]["recommended"] is True      # best GGUF listed first

    bw = catalog.model_catalog("blackwell", 32768, 131072)
    assert bw["providers"] == ["llama", "strata", "basalt"]
    assert bw["basalt"] and all(r["url"].startswith("https://huggingface.co/") for r in bw["basalt"])
    names = [r["filename"] for r in bw["basalt"]]
    assert "Qwen4-35B-A3B-NVFP4.basalt" in names
    assert "Qwen4-35B-A3B-MXFP8.basalt" in names


def test_blackwell_choice_and_basalt_order():
    # RTX 5090: 32 GB VRAM + 64 GB RAM -> NVFP4 pack, pinned first, then docs quality order
    best = catalog.best_model_for("blackwell", 32 * 1024, 64 * 1024)
    assert best["kind"] == "basalt" and best["provider"] == "basalt"
    assert best["filename"] == "Qwen4-35B-A3B-NVFP4.basalt"
    rows = catalog.basalt_rows(32 * 1024, 64 * 1024)
    assert [r["filename"] for r in rows] == [
        "Qwen4-35B-A3B-NVFP4.basalt", "Qwen4-35B-A3B-MXFP8.basalt",
        "Qwen4-35B-A3B-STQ-3.000bpw-16GB.basalt", "Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt",
        "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt",
    ]
    assert rows[0]["recommended"] is True and rows[0]["in_vram"] is True
    assert rows[1]["in_vram"] is False and rows[1]["fits"] is False      # MXFP8 needs a 96 GB card

    # 16 GB Blackwell -> STQ 3.000 (experts 11.39 GiB + 4.5 GiB overhead in VRAM)
    small = catalog.best_model_for("blackwell", 16 * 1024, 64 * 1024)
    assert small["filename"] == "Qwen4-35B-A3B-STQ-3.000bpw-16GB.basalt"
    # 96 GB Blackwell -> MXFP8 (closest to BF16)
    big = catalog.best_model_for("blackwell", 96 * 1024, 128 * 1024)
    assert big["filename"] == "Qwen4-35B-A3B-MXFP8.basalt"
    # 8 GB Blackwell -> smallest STQ pack
    tiny = catalog.best_model_for("blackwell", 8 * 1024, 32 * 1024)
    assert tiny["filename"] == "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt"
    # too small for any pack -> GGUF fallback
    none = catalog.best_model_for("blackwell", 4 * 1024, 16 * 1024)
    assert none["kind"] == "gguf"


def test_provider_choices_grouped_and_defaults():
    bw = catalog.provider_choices("blackwell", 32 * 1024, 64 * 1024)
    assert [g["provider"] for g in bw] == ["basalt", "llama", "strata"]
    assert bw[0]["recommended"] is True
    assert bw[0]["default"] == "Qwen4-35B-A3B-NVFP4.basalt"
    assert sum(1 for g in bw if g["recommended"]) == 1
    assert all(not g["recommended"] for g in bw[1:])
    assert all(m["value"] for g in bw for m in g["models"])
    assert bw[1]["models"][0]["recommended"] is True       # best GGUF listed first
    for g in bw:
        assert g["default"] in [m["value"] for m in g["models"]]
        assert any(m["recommended"] for m in g["models"])

    other = catalog.provider_choices("other", 24 * 1024, 64 * 1024)
    assert [g["provider"] for g in other] == ["llama", "strata"]
    assert other[0]["recommended"] is True
    pick = catalog.best_quant_for(24 * 1024, 64 * 1024)
    assert other[0]["default"] == pick["label"] == other[1]["default"]


def test_gguf_rows_best_first():
    rows = catalog.unsloth_rows(32 * 1024, 64 * 1024)
    assert rows[0]["recommended"] is True
    pick = catalog.best_quant_for(32 * 1024, 64 * 1024)
    assert rows[0]["label"] == pick["label"]
    in_vram = [r for r in rows if r["in_vram"]]
    assert in_vram == sorted(in_vram, key=lambda r: -r["size_bytes"])   # largest first inside VRAM
    assert not rows[1]["recommended"]
