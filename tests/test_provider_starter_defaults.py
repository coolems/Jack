"""Provider config defaults copied from the starter .bat launchers.

starter_defaults.py is the single place the launch flags of llama / strata / basalt come
from; a new provider.json (Providers tab or the Setup wizard) is seeded with them.
"""

import json
import os

from app.server_ui import provider_configs as pc
from utils.init_setup import starter_defaults as sd
from utils.init_setup import steps as st

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LLAMA_BAT = os.path.join(_REPO, "providers", "llama", "ZZZ_LLAMA_QWEN4_Q8_K_XL.bat")
STRATA_BAT = os.path.join(_REPO, "providers", "strata", "ZZZ_STRATA_GGUF.bat")
BASALT_BAT = os.path.join(_REPO, "providers", "basalt", "ZZZ_BASALT_CLI_QWEN4_MXFP8.bat")


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def test_default_config_uses_starter_defaults(monkeypatch, tmp_path):
    monkeypatch.setattr(pc, "_providers_root", lambda: str(tmp_path))

    llama = pc.default_config("llama", "llama")
    args = llama["launch"]["args"]
    assert args[0] == "--jinja"
    assert "-c" in args and args[args.index("-c") + 1] == "262144"
    assert "--spec-type" in args and "draft-mtp" in args
    assert llama["model"]["ctx"] is None
    assert "basalt" not in llama

    strata = pc.default_config("strata", "strata")
    assert strata["launch"]["args"] == ["--parallel", "4"]

    basalt = pc.default_config("basalt", "basalt")
    assert basalt["model"]["ctx"] == 524288
    assert basalt["basalt"] == sd.BASALT_RUN

    custom = pc.default_config("mybox", "custom")
    assert custom["launch"]["args"] == [] and "basalt" not in custom


def test_starter_defaults_match_the_bat_files():
    llama_bat = _read(LLAMA_BAT)
    if llama_bat:
        # the flags come from the llama starter: CTX / KV / NGL / NCMOE / threads / MTP / sampling / DRY
        flat = " ".join(sd.LLAMA_ARGS)
        for token in ("--jinja", "262144", "q8_0", "on", "99", "22", "44",
                      "draft-mtp", "1.0", "20", "0.95", "0.0", "0.3", "1.2",
                      "0.9", "1.9", "4", "1"):
            assert token in flat
        for line in ("CTX=262144", "KVK=q8_0", "NGL=99", "NCMOE=22", "THREADS=22",
                     "THREADSB=44", "DRAFTMAX=3", "TEMP=1.0", "TOPK=20", "TOPP=0.95",
                     "MINP=0.0", "PRES=0.3", "REPEAT=1.2", "DRY=0.9", "PARALLEL=1"):
            assert line in llama_bat, line

    strata_bat = _read(STRATA_BAT)
    if strata_bat:
        assert 'set "PARALLEL=4"' in strata_bat
        assert sd.STRATA_ARGS == ["--parallel", "4"]

    basalt_bat = _read(BASALT_BAT)
    if basalt_bat:
        for line in ("MAX_CONTEXT=524288", "KV=int8", "VISION=dynamic", "MAX_RUNNING=1",
                     "TEMPERATURE=1", "REASONING_EFFORT=low", "PRESENCE=1.5",
                     "PENALTY_LAST_N=600", "ANSWER_ROOM=0", "VRAM_RESERVE=4096",
                     "RAM_RESERVE=4096", "SPEC=8", "STALL_SECONDS=180", "PLE_IO=ram"):
            assert line in basalt_bat, line
        assert sd.BASALT_RUN["max-context"] == 524288
        assert sd.BASALT_RUN["ple-io"] == "ram"
        assert sd.BASALT_RUN["reasoning-effort"] == "low"


def test_basalt_run_config_written_from_knobs(tmp_path):
    cfg = {"model": {"ctx": 131072}, "basalt": {"temperature": 0.7}}
    path = pc._write_basalt_config("basalt", str(tmp_path), cfg, "/m/x.basalt", "127.0.0.1", 8082)
    data = json.loads(open(path, encoding="utf-8").read())
    m = data["models"][0]
    assert m["model"] == "/m/x.basalt" and m["max-context"] == 131072   # model.ctx wins
    assert m["temperature"] == 0.7                                      # cfg["basalt"] override
    # the rest still comes from the starter defaults
    assert m["reasoning-effort"] == "low" and m["presence-penalty"] == 1.5
    assert m["penalty-last-n"] == 600 and m["kv"] == "int8"
    e = data["engine"]
    assert (e["vram-reserve-mib"], e["ram-reserve-mib"], e["spec"], e["ple-io"]) == \
        (4096, 4096, 8, "ram")
    assert data["server"] == {"host": "127.0.0.1", "port": 8082}


def test_wizard_provider_placeholder_uses_starter_defaults():
    llama = st._provider_placeholder("llama", 5000)
    assert llama["launch"]["args"] == sd.LLAMA_ARGS
    basalt = st._provider_placeholder("basalt", 8082)
    assert basalt["model"]["ctx"] == 524288 and basalt["basalt"] == sd.BASALT_RUN
    strata = st._provider_placeholder("strata", 8081)
    assert strata["launch"]["args"] == ["--parallel", "4"]
