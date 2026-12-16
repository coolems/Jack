"""Shared pieces of the vision workers: person detector + identity head ("find the man").

Pipeline (one head trained on top of frozen features):
    frame/photo -> YOLO11n person boxes (COCO class 0) -> crop each person
                -> frozen ViT-B/16 features (torchvision ImageNet weights)
                -> MLP head (trained by vision_train_worker) -> P(this is the target person)

Heavy imports (torch, torchvision, ultralytics, cv2, numpy, PIL) are lazy so this module
imports on a bare interpreter (tests / --help). Detector + backbone weights are cached
under <TRAINING_ROOT>/cache (ultralytics settings + TORCH_HOME), so after the first run
the job works offline.
"""

import json
import os
import shutil
import subprocess
from typing import List

from ..storage import MEDIA_IMAGE_EXT as IMAGE_EXT, MEDIA_VIDEO_EXT as VIDEO_EXT

BACKBONE = "vit_b_16"
EMBED_DIM = 768
DETECTOR = "yolo11n.pt"
PERSON_CLASS = 0
CROP_PAD = 0.08
INPUT_SIZE = 384  # ViT-B/16 SWAG weights were trained at 384x384
_MEAN = (0.485, 0.456, 0.406)
_STD = (0.229, 0.224, 0.225)


def cache_dir() -> str:
    """The training cache folder (weights live there, gitignored)."""
    from ..config import TRAINING_CACHE_DIR
    return TRAINING_CACHE_DIR


def list_files(folder: str, exts) -> List[str]:
    """Image/video files directly inside *folder* (sorted, case-insensitive extension)."""
    if not folder or not os.path.isdir(folder):
        return []
    out = []
    for name in sorted(os.listdir(folder), key=str.lower):
        p = os.path.join(folder, name)
        if os.path.isfile(p) and name.lower().endswith(exts):
            out.append(p)
    return out


def load_rgb(path: str):
    """PIL RGB image of one file."""
    from PIL import Image
    with Image.open(path) as im:
        return im.convert("RGB")


def to_pil(bgr):
    """numpy BGR frame (cv2) -> PIL RGB image."""
    import numpy as np
    from PIL import Image
    return Image.fromarray(np.ascontiguousarray(bgr[:, :, ::-1]))


# --- detector ---------------------------------------------------------------

def load_detector():
    """YOLO11n person detector (weights downloaded once into <cache>/ultralytics)."""
    cache = os.path.join(cache_dir(), "ultralytics")
    os.makedirs(cache, exist_ok=True)
    os.environ["YOLO_CONFIG_DIR"] = cache
    from ultralytics import YOLO
    return YOLO(os.path.join(cache, DETECTOR))


def detect_persons(detector, image, conf: float = 0.25) -> List[List[int]]:
    """Person boxes [x1,y1,x2,y2] for a PIL RGB image or a BGR numpy frame."""
    result = detector.predict(image, classes=[PERSON_CLASS], conf=conf, iou=0.5, verbose=False)[0]
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return []
    return [[int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))]
            for x1, y1, x2, y2 in boxes.xyxy.tolist()]


def pad_box(box, width: int, height: int) -> List[int]:
    """Expand a box by CROP_PAD (so the crop keeps some hair/shoulder context), clipped."""
    x1, y1, x2, y2 = box
    pw, ph = (x2 - x1) * CROP_PAD, (y2 - y1) * CROP_PAD
    return [int(max(0, x1 - pw)), int(max(0, y1 - ph)),
            int(min(width, x2 + pw)), int(min(height, y2 + ph))]


def crop_box(image_pil, box):
    """PIL crop of *box* (padded, clipped to the image)."""
    width, height = image_pil.size
    x1, y1, x2, y2 = pad_box(box, width, height)
    if x2 - x1 < 2 or y2 - y1 < 2:
        return None
    return image_pil.crop((x1, y1, x2, y2))


def person_crops(detector, image_pil, conf: float = 0.25):
    """Crops of every detected person (largest first); [] when nobody was detected."""
    boxes = detect_persons(detector, image_pil, conf=conf)
    boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    crops = []
    for box in boxes:
        crop = crop_box(image_pil, box)
        if crop is not None and crop.size[0] >= 16 and crop.size[1] >= 16:
            crops.append(crop)
    return crops


def augment(crop, count: int, seed: int = 0) -> list:
    """Original crop + (count-1) augmented variants (flip, brightness, contrast, zoom, blur)."""
    import random
    from PIL import ImageEnhance, ImageFilter, ImageOps
    out = [crop]
    rng = random.Random(seed)
    w, h = crop.size
    for _ in range(max(0, count - 1)):
        img = crop
        if rng.random() < 0.5:
            img = ImageOps.mirror(img)
        if rng.random() < 0.6:
            img = ImageEnhance.Brightness(img).enhance(rng.uniform(0.75, 1.25))
        if rng.random() < 0.6:
            img = ImageEnhance.Contrast(img).enhance(rng.uniform(0.75, 1.25))
        if rng.random() < 0.5:
            cw, ch = max(1, int(w * rng.uniform(0.8, 0.95))), max(1, int(h * rng.uniform(0.8, 0.95)))
            x, y = rng.randint(0, max(0, w - cw)), rng.randint(0, max(0, h - ch))
            img = img.crop((x, y, x + cw, y + ch)).resize((w, h))
        if rng.random() < 0.3:
            img = img.filter(ImageFilter.GaussianBlur(1.5))
        out.append(img)
    return out


# --- embedding backbone -----------------------------------------------------

def load_backbone():
    """Frozen torchvision ViT-B/16 feature extractor (weights cached under TORCH_HOME)."""
    from torchvision.models import ViT_B_16_Weights, vit_b_16
    import torch.nn as nn
    model = vit_b_16(weights=ViT_B_16_Weights.IMAGENET1K_SWAG_E2E_V1)
    model.heads = nn.Identity()
    model.eval()
    return model


def _preprocess(crops):
    """PIL crops -> normalized [N,3,224,224] tensor."""
    import numpy as np
    import torch
    from PIL import ImageOps
    arrs = []
    for im in crops:
        fitted = ImageOps.fit(im.convert("RGB"), (INPUT_SIZE, INPUT_SIZE))
        arrs.append(np.asarray(fitted, dtype=np.float32) / 255.0)
    x = torch.from_numpy(np.stack(arrs))
    mean = torch.tensor(_MEAN).view(1, 1, 3)
    std = torch.tensor(_STD).view(1, 1, 3)
    return ((x - mean) / std).permute(0, 3, 1, 2).contiguous()


def embed_images(backbone, crops, device, batch_size: int = 32):
    """Feature vectors [N, EMBED_DIM] (float32, CPU) for a list of PIL crops."""
    import torch
    parts = []
    for i in range(0, len(crops), batch_size):
        batch = _preprocess(crops[i:i + batch_size]).to(device)
        with torch.no_grad():
            parts.append(backbone(batch).float().cpu())
    if not parts:
        return torch.zeros((0, EMBED_DIM))
    return torch.cat(parts)


# --- identity head ----------------------------------------------------------

def build_head(dim: int = EMBED_DIM, hidden: int = 256, classes: int = 2):
    """MLP head: feature vector -> hidden -> 2 logits (0 = other people, 1 = target)."""
    import torch.nn as nn
    return nn.Sequential(nn.Linear(dim, hidden), nn.LayerNorm(hidden), nn.ReLU(),
                         nn.Dropout(0.1), nn.Linear(hidden, classes))


def save_head(path: str, head, meta: dict) -> None:
    import torch
    os.makedirs(os.path.dirname(path), exist_ok=True)
    torch.save({"state_dict": head.state_dict(), "meta": meta}, path)


def load_head(path: str):
    """(head in eval mode, meta dict) from a head.pt written by vision_train_worker."""
    import torch
    blob = torch.load(path, map_location="cpu", weights_only=True)
    meta = blob.get("meta") or {}
    head = build_head(int(meta.get("embed_dim") or EMBED_DIM),
                      int(meta.get("hidden") or 256), int(meta.get("classes") or 2))
    head.load_state_dict(blob["state_dict"])
    head.eval()
    return head, meta


# --- drawing / output -------------------------------------------------------

def draw_detections(frame_bgr, dets, threshold: float) -> None:
    """Draw every box whose score >= threshold (in place): green box + 'name 0.93'."""
    import cv2
    for det in dets:
        if det["score"] < threshold:
            continue
        x1, y1, x2, y2 = det["box"]
        colour = (0, 220, 0)
        cv2.rectangle(frame_bgr, (x1, y1), (x2, y2), colour, 3)
        label = f"{det['label']} {det['score']:.2f}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.8, 2)
        top = max(0, y1 - th - 10)
        cv2.rectangle(frame_bgr, (x1, top), (x1 + tw + 10, y1), colour, -1)
        cv2.putText(frame_bgr, label, (x1 + 5, max(14, y1 - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2, cv2.LINE_AA)


def save_jpeg(path: str, image, quality: int = 92) -> None:
    """Save a PIL image or numpy BGR array as JPEG (creates the folder)."""
    import numpy as np
    from PIL import Image
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if isinstance(image, np.ndarray):
        image = to_pil(image)
    image.convert("RGB").save(path, "JPEG", quality=quality)


def write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


class VideoWriter:
    """H.264 mp4 writer: raw BGR frames piped into ffmpeg (browser-playable output)."""

    def __init__(self, path: str, width: int, height: int, fps: float):
        exe = shutil.which("ffmpeg")
        if not exe:
            raise RuntimeError("ffmpeg is required to write the annotated video (not found on PATH)")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        cmd = [exe, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
               "-s", f"{width}x{height}", "-r", f"{max(fps, 1.0):.3f}", "-i", "-", "-an",
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", path]
        self.path = path
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, frame_bgr) -> None:
        import numpy as np
        self._proc.stdin.write(np.ascontiguousarray(frame_bgr).tobytes())

    def close(self) -> None:
        try:
            self._proc.stdin.close()
        except Exception:
            pass
        err = self._proc.stderr.read().decode("utf-8", "replace") if self._proc.stderr else ""
        code = self._proc.wait()
        if code != 0:
            raise RuntimeError(f"ffmpeg failed ({code}): {err.strip()[-300:]}")

    def abort(self) -> None:
        try:
            self._proc.kill()
        except Exception:
            pass
