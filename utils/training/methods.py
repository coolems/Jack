"""Catalog of training methods for the panel.

The panel shows EVERY method; ones the server does not implement yet are rendered
grayed-out with the reason, so the UI is a complete map, not a hidden feature list.

``available`` is the single source of truth and must match manager.py's spawn-time
validation (kind=="train" accepts "qlora", "lora" and "fft"). Keep them in sync.

Two axes are intentionally listed together:
  * "how much of the weights you touch": qlora, lora, fft
  * "what objective you train on":       sft (the current one), dpo, orpo, grpo, cpt
"""

METHODS = [
    {
        "key": "qlora",
        "label": "QLoRA 4-bit",
        "axis": "weights",
        "available": True,
        "description": "Base model frozen in 4-bit, a small LoRA adapter trained on top. "
                       "Lowest VRAM; the only way to train a 27B on a 32 GB card.",
        "info": "~11-13 GB VRAM (9B) · ~24 GB (27B) · default choice",
    },
    {
        "key": "lora",
        "label": "LoRA 16-bit",
        "axis": "weights",
        "available": True,
        "description": "Base model frozen in bf16, LoRA adapter trained on top. "
                       "Slightly better accuracy than QLoRA, needs more VRAM.",
        "info": "~20-24 GB VRAM (9B) · impossible for 27B on 32 GB",
    },
    {
        "key": "fft",
        "label": "Full finetune (FFT)",
        "axis": "weights",
        "available": True,
        "description": "All weights are trained (no adapter). Best quality per step, but "
                       "optimizer states dominate memory and the learning rate must drop "
                       "to ~1e-5. Produces a full model, not a LoRA adapter.",
        "info": "~24 GB VRAM (2B) · ~98 GB (9B) · ~270 GB (27B) with adamw_8bit. "
                "Fits an H200 (141 GB) up to ~9B; the 5090 (32 GB) can FFT only <=2B.",
    },
    {
        "key": "sft",
        "label": "SFT (objective)",
        "axis": "objective",
        "available": True,
        "description": "Supervised fine-tuning on prompt->answer pairs. This is the "
                       "objective the Train section always runs right now.",
        "info": "needs messages/sharegpt/alpaca .jsonl",
    },
    {
        "key": "dpo",
        "label": "DPO (objective)",
        "axis": "objective",
        "available": False,
        "description": "Direct Preference Optimization: learns from chosen-vs-rejected "
                       "answer pairs, no reward model needed. Polishes style/quality.",
        "reason": "needs a separate worker (different loss + dataset format)",
    },
    {
        "key": "orpo",
        "label": "ORPO (objective)",
        "axis": "objective",
        "available": False,
        "description": "Odds-Ratio Preference Optimization: preference tuning fused "
                       "into SFT in one stage (no reference model).",
        "reason": "needs a separate worker (different loss + dataset format)",
    },
    {
        "key": "grpo",
        "label": "GRPO / RL (objective)",
        "axis": "objective",
        "available": False,
        "description": "Group Relative Policy Optimization: the model answers, a reward "
                       "function scores, it learns by trial. Used for reasoning/agentic.",
        "reason": "needs a reward function + colocated vLLM rollout - a whole new subsystem",
    },
    {
        "key": "cpt",
        "label": "CPT (objective)",
        "axis": "objective",
        "available": False,
        "description": "Continued pretraining on raw domain text (no question/answer). "
                       "Adds new knowledge rather than new behaviour.",
        "reason": "same worker could run it, but needs loss-masking + raw-text dataset support",
    },
]


def list_methods() -> list:
    """Plain copies for the panel (all methods, availability flagged)."""
    return [dict(m) for m in METHODS]
