"""Romanian duplex adaptation: frozen Haru codec/head, LM adapters and input projections.

Training objective (two losses, summed):
  * text: cross-entropy on the next-token stream (PAD/EOP/word ids),
  * audio: a conditional flow-matching velocity loss on the codec latents through the
    frozen MeanFlow head (gradients reach the LM/projectors through cond_proj's input).

Only ``lm.*.q_proj`` / ``lm.*.v_proj`` get LoRA-style adapters and the two audio input
projections' ``fc1`` are unfrozen; the codec and the head stay frozen. The saved artifact
is a Haru overlay (adapted projection weights), not a standalone model - load it with
v_006_ro/app/overlay.py.
"""

import os
from pathlib import Path
import random

from ..config import TRAINING_UPLOADS_DIR
from ..haru_data import Windows, text_grid
from . import common


def install_adapters(model, rank):
    """Wrap lm q_proj/v_proj Linear layers with rank-r adapters; unfreeze audio input fc1.

    Returns the list of (name, wrapper) for the wrapped attention projections.
    """
    import torch
    from torch import nn
    import torch.nn.functional as F

    class AdaptedLinear(nn.Module):
        def __init__(self, base):
            super().__init__()
            self.base = base
            weight = base.weight
            self.a = nn.Parameter(torch.empty(rank, weight.shape[1], device=weight.device))
            nn.init.kaiming_uniform_(self.a, a=5 ** 0.5)
            self.b = nn.Parameter(torch.zeros(weight.shape[0], rank, device=weight.device))

        def forward(self, x):
            return self.base(x) + F.linear(F.linear(x.float(), self.a), self.b).to(x.dtype)

        @torch.no_grad()
        def merged(self):
            return self.base.weight + (self.b @ self.a).to(self.base.weight.dtype)

    layers = []
    for name, module in list(model.lm.named_modules()):
        if name.endswith(('.q_proj', '.v_proj')) and isinstance(module, nn.Linear):
            wrapped = AdaptedLinear(module)
            model.lm.set_submodule(name, wrapped)
            layers.append((name, wrapped))
    if not layers:
        raise ValueError('No supported Haru LM attention projections')
    for proj in (model.user_audio_proj, model.model_audio_proj):
        proj.fc1.weight.requires_grad_(True)
    return layers


def step(model, pcm, tokens, rng):
    """Forward a single window -> (text_loss, audio_flow_loss) plus the tensors needed to
    recompute/verify gradients are left in autograd graph (returned, not detached)."""
    import numpy as np
    import torch
    import torch.nn.functional as F

    channels = np.frombuffer(pcm, dtype='<i2').reshape(-1, 2).T.copy()
    with torch.no_grad():
        raw = model.codec.encode(torch.tensor(channels, device=model.device).float() / 32768)
        user, assistant = raw[0:1], raw[1:2]
    ids = torch.tensor([tokens], device=model.device)
    embeds = model.embed(ids[:, :-1], assistant[:, :-1], user[:, 1:])
    hidden = model.lm(inputs_embeds=embeds, use_cache=False).last_hidden_state
    ce = F.cross_entropy(model.logits(hidden)[0], ids[0, 1:])
    target = model.scale_latents(assistant[0, 1:]).to(model.dtype)
    noise = torch.randn_like(target)
    # Conditional flow matching (instantaneous velocity); not Saturn's or an unpublished
    # MeanFlow training loss. The pretrained head stays frozen - gradients reach the LM
    # and projectors through cond_proj's input.
    t = rng.random()
    cond = model.head.cond_proj(hidden[0])
    velocity = model.head.velocity(
        noise.lerp(target, t), cond, t, 0.,
        torch.ones(noise.shape[0], device=model.device, dtype=torch.float32),
    )
    flow = F.mse_loss(velocity.float(), (target - noise).float())
    return ce, flow


def _snapshot(model, layers):
    """Identity of the frozen codec/head and the adapter B matrices (the first adapter
    weights to move, since LoRA's ``B=0`` init zeroes A's gradient at step 0)."""
    import torch
    codec_w = model.codec.encoder.head.weight.detach().clone()
    head_w = model.head.final.proj.weight.detach().clone()
    b_vals = {n: w.b.detach().clone() for n, w in layers}
    return codec_w, head_w, b_vals


def train_one_step(model, layers, opt, pcm, tokens, rng):
    """Backward + clip + optimizer step + zero-grad. Returns a diagnostic dict (never raises
    on non-finite gradients - it records them so the caller/log can show exactly what broke)."""
    import torch

    before = _snapshot(model, layers)
    ce, flow = step(model, pcm, tokens, rng)
    loss = ce + flow
    loss.backward()
    params = [p for p in model.parameters() if p.requires_grad]
    grad_norm = None
    grad_finite = True
    try:
        grad_norm = float(torch.nn.utils.clip_grad_norm_(params, 1., error_if_nonfinite=True))
    except RuntimeError:
        grad_finite = False
    if grad_finite:
        opt.step()
    opt.zero_grad(set_to_none=True)

    after = _snapshot(model, layers)
    codec_frozen = bool(torch.equal(before[0], after[0]))
    head_frozen = bool(torch.equal(before[1], after[1]))
    # B moves first under LoRA init; A catches up on later steps. Either counts as "the
    # adapter learned", checked by value (grads are cleared by zero_grad above).
    adapter_moved = False
    for _n, w in layers:
        if not torch.equal(before[2][_n], after[2][_n]):
            adapter_moved = True
            break
    return {
        'loss': float(loss.detach()),
        'ce': float(ce.detach()),
        'flow': float(flow.detach()),
        'grad_norm': grad_norm,
        'grad_finite': grad_finite,
        'loss_finite': bool(torch.isfinite(loss.detach())),
        'codec_frozen': codec_frozen,
        'head_frozen': head_frozen,
        'adapter_moved': adapter_moved,
    }


def run(job):
    import torch
    from haru import HaruModel
    from safetensors.torch import save_file

    cfg = common.read_config(job)
    root = Path(TRAINING_UPLOADS_DIR).resolve()
    dataset = (root / cfg['dataset']).resolve()
    if dataset.parent != root or dataset.suffix.lower() != '.zip':
        raise ValueError('Select one uploaded ZIP by filename')
    base = Path(os.environ['COOLEMS_HARU_BASE']).resolve(strict=True)
    epochs = int(cfg.get('epochs', 1))
    if not 1 <= epochs <= 100:
        raise ValueError('Epochs must be 1..100')
    if not torch.cuda.is_available():
        raise RuntimeError('CUDA required on the Haru training server')
    rng = random.Random(42)
    torch.manual_seed(42)
    data = Windows(dataset)
    try:
        model = HaruModel.from_pretrained(str(base), device='cuda')
        layers = install_adapters(model, 8)
        model.train()  # harmless for frozen codec/head (no dropout); correct for adapters
        params = [p for p in model.parameters() if p.requires_grad]
        opt = torch.optim.AdamW(params, lr=0.0001)
        order = list(range(len(data.rows)))
        output = Path(common.job_dir(job)) / 'haru-ro.safetensors'
        step_count = 0
        for epoch in range(epochs):
            rng.shuffle(order)
            for i, idx in enumerate(order):
                if common.should_stop(job):
                    common.mark_stopped(job)
                    return common.STOPPED_EXIT
                pcm, length, turns = data.window(idx)
                ids = text_grid(length, turns, model.tokenizer, model.config.pad_token_id, model.config.eop_token_id)
                diag = train_one_step(model, layers, opt, pcm, ids, rng)
                step_count += 1
                if step_count == 1 or not diag['grad_finite']:
                    # First step (and any non-finite step) is logged with full verification
                    # so a bad run is diagnosed immediately instead of silently diverging.
                    common.emit(job, 'verify',
                                loss_finite=diag['loss_finite'],
                                grad_finite=diag['grad_finite'],
                                codec_frozen=diag['codec_frozen'],
                                head_frozen=diag['head_frozen'],
                                adapter_moved=diag['adapter_moved'],
                                peak_vram_gb=round(torch.cuda.max_memory_allocated() / 1e9, 2),
                                sample=step_count)
                    if not diag['grad_finite']:
                        return common.fail(job, 'Non-finite gradient on step %d - check worker.log' % step_count)
                common.emit(job, 'progress',
                            step=epoch * len(order) + i + 1,
                            total_steps=epochs * len(order),
                            epoch=epoch + 1,
                            loss=diag['loss'],
                            ce=diag['ce'],
                            flow=diag['flow'],
                            grad_norm=diag['grad_norm'],
                            peak_vram_gb=round(torch.cuda.max_memory_allocated() / 1e9, 2))
            tensors = {'lm.' + n + '.weight': m.merged().cpu().contiguous() for n, m in layers}
            for n in ('model_audio_proj', 'user_audio_proj'):
                tensors[n + '.fc1.weight'] = getattr(model, n).fc1.weight.detach().cpu().contiguous()
            from hashlib import sha256
            stamp = sha256((base / 'config.json').read_bytes() + (base / 'tokenizer.json').read_bytes()).hexdigest()
            tmp = output.with_suffix('.partial')
            save_file(tensors, str(tmp), metadata={'format': 'edupex-haru-overlay-v1', 'config_tokenizer': stamp})
            tmp.replace(output)
            common.emit(job, 'epoch_saved', epoch=epoch + 1, path=str(output))
        common.mark_done(job, str(output.parent))
        return 0
    finally:
        data.close()


def main():
    job = common.job_id_from_dir(common.parse_job_dir_arg())
    common.mark_running(job, os.getpid())
    try:
        return run(job)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return common.fail(job, str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
