"""vision_train worker: learn to recognise ONE person from a folder of photos.

Config keys (paths: relative -> training root, or absolute):
    reference_dir   folder of photos of the target person (required)
    negative_dir    folder of photos of OTHER people (optional, recommended)
    video_path      video used to harvest extra negative people crops (optional)
    epochs (30), learning_rate (0.001), augment (8), threshold (0.7), label ("target")
    job_name        stored in config.json for the folder name

How the dataset is built (no manual labelling):
    reference_dir photos -> YOLO11n person box (largest; whole photo if nobody found)
                         -> crop -> augment xN   -> positives
    negative_dir photos  -> every person crop -> augment -> negatives
    video_path           -> sampled frames -> person crops whose embedding is NOT close
                            to the target (cosine <= 0.85) -> negatives

Outputs (in the job folder):
    model/head.pt + model/model.json   trained head + meta (backbone, threshold, label)
    report.json                        counts, validation accuracy / precision / recall
    preview.jpg                        sample of positives + negatives with predicted scores
"""

import os
import sys

from . import common

DEFAULTS = {"epochs": 30, "learning_rate": 0.001, "augment": 8, "threshold": 0.7,
            "label": "target"}
VIDEO_SAMPLE_FRAMES = 48
SAME_PERSON_COS = 0.85
HIDDEN = 256


def _split(n: int, rng, frac: float = 0.2):
    """(train_indices, val_indices) of n samples; no validation slice for tiny classes."""
    import torch
    perm = torch.randperm(n, generator=rng).tolist()
    n_val = int(round(n * frac)) if n >= 5 else 0
    return perm[n_val:], perm[:n_val]


def _positives(job_id, detector, vc, files, aug_n: int):
    crops = []
    no_person = 0
    for i, path in enumerate(files):
        image = vc.load_rgb(path)
        found = vc.person_crops(detector, image)
        if not found:
            no_person += 1
            found = [image]
        crops.extend(vc.augment(found[0], aug_n, seed=i))
        common.emit(job_id, "progress", message=f"Reference photos {i + 1}/{len(files)}",
                    step=i + 1, total_steps=len(files),
                    percent=round(100.0 * (i + 1) / len(files), 1))
    if no_person:
        common.emit(job_id, "log", message=f"{no_person} photo(s) had no detectable person - "
                                           "the whole photo was used as the crop")
    return crops


def _negative_photos(job_id, detector, vc, files, aug_n: int):
    crops = []
    for i, path in enumerate(files):
        image = vc.load_rgb(path)
        found = vc.person_crops(detector, image) or [image]
        for crop in found:
            crops.extend(vc.augment(crop, max(1, aug_n // 2), seed=1000 + i))
        if (i + 1) % 5 == 0 or i + 1 == len(files):
            common.emit(job_id, "log", message=f"Negative photos {i + 1}/{len(files)} · "
                                               f"{len(crops)} crop(s) so far")
    return crops


def _video_crops(job_id, detector, vc, backbone, device, video_path: str, target_mean):
    """(frames sampled, person crops NOT looking like the target, skipped-as-target count)."""
    import cv2
    import torch
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"Could not open video: {video_path}")
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        step = max(1, total // VIDEO_SAMPLE_FRAMES) if total > 0 else 15
        sampled, crops, idx = 0, [], 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if idx % step == 0:
                sampled += 1
                crops.extend(vc.person_crops(detector, vc.to_pil(frame)))
            idx += 1
    finally:
        cap.release()
    if not crops:
        return sampled, [], 0
    feats = torch.nn.functional.normalize(vc.embed_images(backbone, crops, device), dim=1)
    sims = (feats @ target_mean).tolist()
    kept = [c for c, s in zip(crops, sims) if s <= SAME_PERSON_COS]
    return sampled, kept, len(crops) - len(kept)


def _validation(head, X_val, y_val, device):
    import torch
    if len(y_val) == 0:
        return None
    with torch.no_grad():
        probs = torch.softmax(head(X_val.to(device)), dim=1)[:, 1].cpu()
    truth = y_val.float()
    pred = (probs >= 0.5).float()
    tp = float(((pred == 1) & (truth == 1)).sum())
    fp = float(((pred == 1) & (truth == 0)).sum())
    fn = float(((pred == 0) & (truth == 1)).sum())
    return {
        "samples": int(len(truth)),
        "accuracy": round(float((pred == truth).float().mean()), 3),
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None,
    }


def _preview(path: str, head, X_pos, pos_crops, X_neg, neg_crops, device) -> None:
    """Sample grid: top row = target crops, bottom row = other-people crops, with scores."""
    import torch
    from PIL import Image, ImageDraw
    tile = 128
    picks = []
    for row, (X, crops) in enumerate(((X_pos, pos_crops), (X_neg, neg_crops))):
        n = min(4, len(crops))
        if not n:
            continue
        idx = sorted({int(round(i * (len(crops) - 1) / max(1, n - 1))) for i in range(n)})
        with torch.no_grad():
            probs = torch.softmax(head(X[idx].to(device)), dim=1)[:, 1].cpu().tolist()
        picks.extend((row, c, crops[i], s) for c, (i, s) in enumerate(zip(idx, probs)))
    grid = Image.new("RGB", (tile * 4, tile * 2), (24, 24, 28))
    draw = ImageDraw.Draw(grid)
    for row, col, crop, score in picks:
        x, y = col * tile, row * tile
        grid.paste(crop.convert("RGB").resize((tile, tile)), (x, y))
        draw.rectangle([x, y + tile - 16, x + tile, y + tile], fill=(0, 0, 0))
        good = (row == 0) == (score >= 0.5)
        draw.text((x + 4, y + tile - 15), f"{'pos' if row == 0 else 'neg'} {score:.2f}",
                  fill=(120, 255, 120) if good else (255, 120, 120))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    grid.save(path, "JPEG", quality=92)


def run(job_id: str, cfg: dict) -> int:
    import torch
    from . import vision_common as vc

    ref_dir = cfg.get("reference_dir") or ""
    ref_files = vc.list_files(ref_dir, vc.IMAGE_EXT)
    if not ref_files:
        return common.fail(job_id, f"No photos found in the reference folder: {ref_dir or '<none>'}")

    label = str(cfg.get("label") or DEFAULTS["label"]).strip() or DEFAULTS["label"]
    aug_n = max(1, int(cfg.get("augment") or DEFAULTS["augment"]))
    epochs = max(1, int(cfg.get("epochs") or DEFAULTS["epochs"]))
    lr = float(cfg.get("learning_rate") or DEFAULTS["learning_rate"])
    threshold = float(cfg.get("threshold") or DEFAULTS["threshold"])
    device = "cuda" if torch.cuda.is_available() else "cpu"

    common.emit(job_id, "log", message="Loading person detector (YOLO11n) and feature "
                                       f"backbone (ViT-B/16) on {device}")
    detector = vc.load_detector()
    backbone = vc.load_backbone().to(device)

    common.emit(job_id, "log", message=f"Reference photos: {len(ref_files)} in {ref_dir}")
    pos_crops = _positives(job_id, detector, vc, ref_files, aug_n)
    base_pos = pos_crops[::aug_n]  # the un-augmented crop of each reference photo

    neg_crops = []
    neg_files = vc.list_files(cfg.get("negative_dir") or "", vc.IMAGE_EXT)
    if neg_files:
        common.emit(job_id, "log", message=f"Negative photos: {len(neg_files)}")
        neg_crops.extend(_negative_photos(job_id, detector, vc, neg_files, aug_n))

    video_path = cfg.get("video_path")
    if video_path:
        common.emit(job_id, "log", message=f"Scanning video for other people: {video_path}")
        pos_feats = torch.nn.functional.normalize(
            vc.embed_images(backbone, base_pos, device), dim=1)
        target_mean = torch.nn.functional.normalize(
            pos_feats.mean(0, keepdim=True), dim=1)[0]
        try:
            sampled, kept, skipped = _video_crops(job_id, detector, vc, backbone, device,
                                                  video_path, target_mean)
        except ValueError as exc:
            return common.fail(job_id, str(exc))
        neg_crops.extend(kept)
        common.emit(job_id, "log", message=f"Video: sampled {sampled} frame(s), kept {len(kept)} "
                                           f"other-person crop(s) ({skipped} looked like the target)")

    if not neg_crops:
        return common.fail(
            job_id,
            "No negatives: add photos of OTHER people in the negatives folder, or a video that "
            "shows other people. Without negatives the model would learn 'any person = target'.",
        )

    common.emit(job_id, "log", message=f"Embedding {len(pos_crops)} positive + "
                                       f"{len(neg_crops)} negative crop(s)")
    X_pos = vc.embed_images(backbone, pos_crops, device)
    X_neg = vc.embed_images(backbone, neg_crops, device)
    X = torch.cat([X_pos, X_neg])
    y = torch.cat([torch.ones(len(pos_crops)), torch.zeros(len(neg_crops))]).long()
    n_pos = len(pos_crops)

    rng = torch.Generator().manual_seed(3407)
    pos_train, pos_val = _split(n_pos, rng)
    neg_train, neg_val = _split(len(neg_crops), rng)
    train_idx = pos_train + [n_pos + i for i in neg_train]
    val_idx = pos_val + [n_pos + i for i in neg_val]

    head = vc.build_head(hidden=HIDDEN).to(device)
    optimiser = torch.optim.Adam(head.parameters(), lr=lr)
    loss_fn = torch.nn.CrossEntropyLoss()
    X_train, y_train = X[train_idx].to(device), y[train_idx].to(device)
    batch = min(64, len(train_idx))
    order_gen = torch.Generator().manual_seed(7)
    loss_value = 0.0
    for epoch in range(epochs):
        head.train()
        order = torch.randperm(len(train_idx), generator=order_gen)
        total = 0.0
        for i in range(0, len(train_idx), batch):
            idx = order[i:i + batch]
            optimiser.zero_grad()
            loss = loss_fn(head(X_train[idx]), y_train[idx])
            loss.backward()
            optimiser.step()
            total += float(loss.item()) * len(idx)
        loss_value = round(total / len(train_idx), 4)
        percent = round(100.0 * (epoch + 1) / epochs, 1)
        common.emit(job_id, "progress",
                    message=f"Epoch {epoch + 1}/{epochs} · loss {loss_value:.4f}",
                    epoch=epoch + 1, epochs=epochs, percent=percent, loss=loss_value)
        if common.should_stop(job_id):
            common.mark_stopped(job_id)
            return common.STOPPED_EXIT

    head.eval()
    validation = _validation(head, X[val_idx], y[val_idx], device) if val_idx else None

    job_dir = common.job_dir(job_id)
    model_dir = os.path.join(job_dir, "model")
    meta = {"label": label, "backbone": vc.BACKBONE, "embed_dim": vc.EMBED_DIM, "hidden": HIDDEN,
            "classes": 2, "threshold": threshold, "positives": len(pos_crops),
            "negatives": len(neg_crops), "epochs": epochs, "final_loss": loss_value}
    vc.save_head(os.path.join(model_dir, "head.pt"), head, meta)
    vc.write_json(os.path.join(model_dir, "model.json"), meta)
    report = {"positives": len(pos_crops), "negatives": len(neg_crops),
              "reference_photos": len(ref_files), "negative_photos": len(neg_files),
              "video_used": bool(video_path), "epochs": epochs, "final_loss": loss_value,
              "validation": validation}
    vc.write_json(os.path.join(job_dir, "report.json"), report)
    _preview(os.path.join(job_dir, "preview.jpg"), head, X_pos, pos_crops, X_neg, neg_crops,
             device)
    acc = f"{validation['accuracy']:.0%}" if validation else "n/a"
    common.emit(job_id, "result",
                message=f"Head trained for '{label}': {len(pos_crops)} positive / "
                        f"{len(neg_crops)} negative crops · val accuracy {acc}",
                positives=len(pos_crops), negatives=len(neg_crops), validation=validation)
    return 0


def main() -> int:
    job_dir_path = common.parse_job_dir_arg()
    job_id = common.job_id_from_dir(job_dir_path)
    cfg = common.read_config(job_id)
    common.mark_running(job_id, os.getpid())
    common.emit(job_id, "log", message="Vision training worker started")
    try:
        from .. import runtime as training_runtime
        training_runtime.ensure_job_requirements(
            job_dir_path, on_event=lambda msg: common.emit(job_id, "log", message=msg))
    except Exception as exc:
        return common.fail(job_id, f"Vision requirements install failed: {exc}")
    try:
        code = run(job_id, cfg)
    except Exception as exc:
        return common.fail(job_id, f"Vision training failed: {exc}")
    if code == 0:
        common.mark_done(job_id, os.path.join(job_dir_path, "model"))
    return code


if __name__ == "__main__":
    sys.exit(main())
