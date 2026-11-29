"""Deterministic smoke harness for the Romanian Haru training step.

Run WITHOUT the job machinery - it proves the loss/backward/gradient semantics and the
frozen/identity checks before a full dataset run is ever launched.

Usage (from the repo root, with the Haru venv on the path):

    # reduced model, CPU, no checkpoint / no CUDA (verifies semantics only)
    python -m utils.training.workers.haru_smoke --reduced

    # real checkpoint on GPU (records peak VRAM)
    set COOLEMS_HARU_BASE=<dir with config.json + model.safetensors + tokenizer.json>
    python -m utils.training.workers.haru_smoke --real

Pass condition: a completed optimizer update where the text/audio losses are finite, the
gradient is finite, at least one adapter parameter changed, and the codec + head stayed
bit-for-bit identical.
"""

import argparse
import os
import random
import sys


class _Enc:
    def __init__(self, ids):
        self.ids = ids


class _Tok:
    """Stub tokenizer: one deterministic in-vocab token per turn (never pad/eop)."""
    def __init__(self):
        self._n = 0

    def encode(self, text, add_special_tokens=False):
        self._n += 1
        return _Enc([(hash(text) % 500) + 2])


def _reduced_model():
    from haru.config import CodecConfig, HaruConfig, HeadConfig
    from haru.models.haru import HaruModel

    lm = {
        "model_type": "qwen3_5_text",
        "vocab_size": 1024,
        "hidden_size": 128,
        "intermediate_size": 512,
        "num_hidden_layers": 2,
        "num_attention_heads": 4,
        "num_key_value_heads": 2,
        "head_dim": 32,
        "hidden_act": "silu",
        "max_position_embeddings": 2048,
        "rms_norm_eps": 1e-6,
        "attention_bias": False,
        "attention_dropout": 0.0,
        "attn_output_gate": True,
        "full_attention_interval": 1,
        "layer_types": ["full_attention", "full_attention"],
        "linear_conv_kernel_dim": 4,
        "linear_key_head_dim": 32,
        "linear_value_head_dim": 32,
        "linear_num_key_heads": 4,
        "linear_num_value_heads": 4,
        "mamba_ssm_dtype": "float32",
        "partial_rotary_factor": 0.25,
        "tie_word_embeddings": True,
        "initializer_range": 0.02,
        "eos_token_id": 1000,
        "attn_implementation": "eager",
    }
    config = HaruConfig(
        latent_dim=16,
        pad_token_id=0,
        eop_token_id=1,
        lm=lm,
        codec=CodecConfig(latent_dim=16, base_channels=8,
                          encoder_depths=(1, 1, 1, 1, 1, 1, 1),
                          decoder_depths=(1, 1, 1, 1, 1, 1, 1)),
        head=HeadConfig(hidden_size=128, latent_dim=16, num_layers=1, ffn_ratio=2.0),
    )
    model = HaruModel(config).to(dtype=None)  # float32 on CPU
    # Mimic HaruModel.from_pretrained: freeze every parameter, then install_adapters
    # unfreezes only the audio input fc1 and the adapter matrices.
    model.requires_grad_(False)
    model.tokenizer = _Tok()
    return model


def _real_model():
    import torch
    from haru import HaruModel
    base = os.environ["COOLEMS_HARU_BASE"]
    model = HaruModel.from_pretrained(base, device="cuda")
    return model


def _make_pcm(frames):
    import numpy as np
    rng = np.random.default_rng(0)
    samples = frames * 3200
    # small stereo signal so codec latents are non-trivial
    pcm = (rng.standard_normal((samples, 2)) * 2000).astype("<i2")
    return pcm.tobytes()


def _make_turns(frames, tokenizer):
    """Two assistant turns whose frame intervals are sized to the real token count."""
    texts = ["doi plus doi", "patru"]
    turns = []
    cursor = 0
    for text in texts:
        n = len(tokenizer.encode(text, add_special_tokens=False).ids)
        span = n + 2  # EOP at start + one slot per token, with a safety slot
        turns.append({"start": cursor, "end": cursor + span, "text": text})
        cursor += span
    if cursor > frames:
        raise ValueError("smoke window too small for the two turns")
    # extend the last turn to the window end so the grid covers every frame
    turns[-1]["end"] = frames
    return turns


def main(argv=None):
    args = _parse(argv)
    import torch
    from .haru_worker import install_adapters, train_one_step
    from ..haru_data import text_grid

    if args.real:
        if not torch.cuda.is_available():
            print("FAIL: CUDA required for --real; use --reduced for a CPU semantic check")
            return 2
        model = _real_model()
    else:
        model = _reduced_model()

    frames = 12
    pcm = _make_pcm(frames)
    turns = _make_turns(frames, model.tokenizer)
    ids = text_grid(frames, turns, model.tokenizer, model.config.pad_token_id, model.config.eop_token_id)

    print(f"[smoke] model on {model.device}, dtype {model.dtype}")
    print(f"[smoke] token grid: {ids}")

    layers = install_adapters(model, 4)
    params = [p for p in model.parameters() if p.requires_grad]
    print(f"[smoke] trainable params: {len(params)}")
    opt = torch.optim.AdamW(params, lr=1e-3)
    rng = random.Random(42)
    torch.manual_seed(42)

    diag = train_one_step(model, layers, opt, pcm, ids, rng)
    peak = torch.cuda.max_memory_allocated() / 1e9 if torch.cuda.is_available() else 0.0

    print("\n=== result ===")
    for k, v in diag.items():
        print(f"  {k:>14}: {v}")
    print(f"  peak_vram_gb: {round(peak, 2)}")

    ok = (diag['loss_finite'] and diag['grad_finite'] and diag['adapter_moved']
          and diag['codec_frozen'] and diag['head_frozen'])
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


def _parse(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--reduced", action="store_true", help="tiny CPU model, semantics only")
    g.add_argument("--real", action="store_true", help="real checkpoint on GPU")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
