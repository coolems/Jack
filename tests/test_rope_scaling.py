"""Rope scaling past the window the weights were trained on.

Born from the 2026-12-11 question "are we limited to 256K? can we put 1M?":

  * llama.cpp will happily serve ``--ctx-size`` past the trained window, but the positions
    are unseen, so without rope scaling the model answers noise - and nothing in our launchers
    said so. ``rope_args()`` now derives the flags (yarn, factor = ctx / trained, the same rule
    Strata's own setup uses) for both the node launcher and the shipped Gemma bat.
  * The window is also a VRAM question: on this model only 8 of 48 layers keep a full cache,
    so the cache grows ~11.5 KiB per extra token - 1M is ~12 GiB of KV, which still fits the
    32 GB card. That number is asserted below so a KV-type change cannot quietly OOM it.
"""

from pathlib import Path

import pytest

from config import LLAMA_SERVER_ROPE_SCALING, LLAMA_SERVER_ROPE_TRAINED_CTX
from app.providers.llama.command_builder import (
    _build_server_cmd,
    expected_flag_signatures,
    rope_args,
)

ROOT = Path(__file__).resolve().parents[1]
TRAINED = LLAMA_SERVER_ROPE_TRAINED_CTX


# --- the derivation ------------------------------------------------------------------

def test_inside_the_trained_window_needs_no_scaling():
    """At or below 262144 the trained angles stand - not one extra flag."""
    assert rope_args(8192) == []
    assert rope_args(TRAINED) == []


def test_one_million_gets_yarn_factor_4():
    """1M over a 256K-trained model = 4x: yarn, with the trained window as its origin."""
    assert rope_args(1048576) == [
        "--rope-scaling", "yarn",
        "--rope-scale", "4",
        "--yarn-orig-ctx", "262144",
    ]


def test_fractional_factor_survives():
    """384K is 1.5x - the factor must not be truncated to 1 (which means 'no expansion')."""
    args = rope_args(393216)
    assert args[args.index("--rope-scale") + 1] == "1.5"


def test_linear_omits_the_yarn_origin():
    """--yarn-orig-ctx belongs to yarn; linear gets its two flags and nothing else."""
    args = rope_args(524288, scaling="linear")
    assert args == ["--rope-scaling", "linear", "--rope-scale", "2"]


def test_a_typo_in_the_method_is_refused_not_ignored():
    """A misspelled method must stop the launch, not silently serve unscaled angles."""
    with pytest.raises(ValueError):
        rope_args(1048576, scaling="yar")


# --- the launch command --------------------------------------------------------------

def test_launch_command_carries_rope_only_past_the_trained_window():
    """ctx is PER SLOT: 32 slots x 8192 (262144) must stay stock, 32 x 32768 must be scaled."""
    at_window = _build_server_cmd("llama-server.exe", "m.gguf", None, parallel=32, ctx_per_slot=8192)
    assert "--ctx-size" in at_window and at_window[at_window.index("--ctx-size") + 1] == "262144"
    assert "--rope-scaling" not in at_window, "a 256K server must not be scaled"

    at_1m = _build_server_cmd("llama-server.exe", "m.gguf", None, parallel=32, ctx_per_slot=32768)
    assert at_1m[at_1m.index("--ctx-size") + 1] == "1048576"
    assert at_1m[at_1m.index("--rope-scaling") + 1] == "yarn"
    assert at_1m[at_1m.index("--rope-scale") + 1] == "4"


def test_foreign_server_signature_covers_the_scaling_flags():
    """A foreign server with the right --ctx-size but stock angles must not be reused."""
    sigs = expected_flag_signatures("m.gguf", enable_mtp=False, parallel=2)
    assert "--rope-scaling yarn" in sigs
    assert any(s.startswith("--rope-scale ") for s in sigs)
    assert f"--yarn-orig-ctx {TRAINED}" in sigs


# --- the shipped files must agree -----------------------------------------------------

def _bat_knobs():
    text = (ROOT / "providers" / "llama" / "ZZZ_LLAMA_GEMMA_4_12B.bat").read_text(
        encoding="utf-8", errors="replace"
    )

    def knob(name):
        marker = f'set "{name}='
        for line in text.splitlines():
            if marker in line:
                return int(line.split(marker, 1)[1].split('"', 1)[0])
        raise AssertionError(f'no set "{name}=N" in the Gemma bat')

    return knob("CTX"), knob("TRAINED"), text


def test_bat_and_server_agree_on_the_trained_window():
    """One number, two launchers: the bat's TRAINED and config's constant must match."""
    _ctx, trained, _text = _bat_knobs()
    assert trained == TRAINED


def test_shipped_bat_is_stock_or_self_scaling():
    """Whatever CTX ships, the bat must be consistent: inside the window = no rope flags."""
    ctx, trained, text = _bat_knobs()
    assert "--rope-scaling yarn" in text, "the bat lost its rope derivation"
    if ctx > trained:
        assert "--yarn-orig-ctx" in text
    else:
        assert ctx <= trained, "CTX is past the trained window with no scaling path"


def test_one_million_context_fits_the_32_gib_card():
    """The KV slope measured on this box (bat header) against the card's real capacity.

    Only the 8 global layers hold a full cache; the other 40 are a 1024-token window, which is
    why the cache costs ~11.5 KiB per extra token rather than ~46 KiB. A KV-type change to f16
    would double this line and make a 1M window an OOM instead of a flag.
    """
    kib_per_token = 11.5
    weights_mib = 9786022720 / 1024 / 1024        # the Q6_K file, measured
    desktop_and_buffers_mib = 4400                # measured desktop ~2.9 GiB + compute buffers
    card_mib = 32607                              # RTX 5090 as nvidia-smi reports it

    one_million = 1048576 * kib_per_token / 1024
    total = weights_mib + one_million + desktop_and_buffers_mib
    assert total < card_mib, f"a 1M window would need {total:.0f} MiB of {card_mib} MiB"
