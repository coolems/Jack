"""vision_run worker: run a trained person head over a video and draw bounding boxes.

Config keys (paths: relative -> training root, or absolute):
    vision_job     id of a finished vision_train job (its model/head.pt is used)
    video_path     the mp4 (or mov/mkv/avi/webm) to process
    threshold      score needed to draw a box (default: the value stored in the model)
    stride         run the detector on every Nth frame (default 2; other frames repeat
                   the boxes of the last processed frame)
    output_name    annotated file name inside out/ (default annotated.mp4)
    job_name       stored in config.json for the folder name

Outputs (in the job folder):
    out/<output_name>    H.264 mp4 with the target box + "label 0.93" drawn on every hit
    out/detections.json  per hit frame: frame index, time, target boxes + scores
    out/preview.jpg      the frame with the highest target score, annotated
"""

import os
import sys

from . import common

DEFAULTS = {"stride": 2, "output_name": "annotated.mp4"}
PROGRESS_EVERY = 10


def _load_model(vision_job: str):
    """(head, meta) of a finished vision_train job; raises ValueError when missing."""
    from .. import jobs
    from . import vision_common as vc
    try:
        folder = jobs.job_dir(vision_job)
    except ValueError:
        raise ValueError(f"Invalid trained job id: {vision_job!r}")
    path = os.path.join(folder, "model", "head.pt")
    if not os.path.isfile(path):
        raise ValueError(f"Trained model not found in job {vision_job} (model/head.pt missing)")
    return vc.load_head(path)


def _score_frame(vc, torch, detector, backbone, head, device, frame, label):
    """[{box, score, label}] for every person box of one BGR frame."""
    boxes = vc.detect_persons(detector, frame)
    if not boxes:
        return []
    height, width = frame.shape[:2]
    crops, kept = [], []
    for box in boxes:
        x1, y1, x2, y2 = vc.pad_box(box, width, height)
        if x2 - x1 >= 16 and y2 - y1 >= 16:
            crops.append(vc.to_pil(frame[y1:y2, x1:x2]))
            kept.append(box)
    if not crops:
        return []
    feats = vc.embed_images(backbone, crops, device)
    with torch.no_grad():
        probs = torch.softmax(head(feats.to(device)), dim=1)[:, 1].cpu().tolist()
    return [{"box": box, "score": round(float(score), 3), "label": label}
            for box, score in zip(kept, probs)]


def run(job_id: str, cfg: dict) -> int:
    import cv2
    import torch
    from . import vision_common as vc

    vision_job = str(cfg.get("vision_job") or "").strip()
    if not vision_job:
        return common.fail(job_id, "vision_job (the trained vision_train job id) is required")
    try:
        head, meta = _load_model(vision_job)
    except ValueError as exc:
        return common.fail(job_id, str(exc))

    video_path = cfg.get("video_path") or ""
    if not video_path or not os.path.isfile(video_path):
        return common.fail(job_id, f"Video not found: {video_path or '<none>'}")
    label = str(meta.get("label") or "target")
    threshold = float(cfg.get("threshold") or meta.get("threshold") or 0.7)
    stride = max(1, int(cfg.get("stride") or DEFAULTS["stride"]))
    output_name = os.path.basename(str(cfg.get("output_name") or DEFAULTS["output_name"]))

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return common.fail(job_id, f"Could not open video: {video_path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if width <= 0 or height <= 0:
        cap.release()
        return common.fail(job_id, "Could not read the video frame size")

    device = "cuda" if torch.cuda.is_available() else "cpu"
    common.emit(job_id, "log", message=f"Loading detector + backbone on {device} for "
                                       f"'{label}' (threshold {threshold}, stride {stride})")
    detector = vc.load_detector()
    backbone = vc.load_backbone().to(device)
    head = head.to(device).eval()

    out_dir = os.path.join(common.job_dir(job_id), "out")
    os.makedirs(out_dir, exist_ok=True)
    out_video = os.path.join(out_dir, output_name)
    writer = vc.VideoWriter(out_video, width, height, fps)

    hits, last_dets, processed = [], [], 0
    best_score, best_frame = -1.5, None
    index = 0
    try:
        while True:
            if common.should_stop(job_id):
                writer.abort()
                common.mark_stopped(job_id)
                return common.STOPPED_EXIT
            ok, frame = cap.read()
            if not ok:
                break
            if index % stride == 0:
                processed += 1
                last_dets = _score_frame(vc, torch, detector, backbone, head, device,
                                         frame, label)
                found = [d for d in last_dets if d["score"] >= threshold]
                if found:
                    hits.append({"frame": index, "time_s": round(index / fps, 2),
                                 "boxes": found})
                top = max((d["score"] for d in last_dets), default=None)
                annotated = frame.copy()
                vc.draw_detections(annotated, last_dets, threshold)
                if top is not None and top > best_score:
                    best_score, best_frame = top, annotated
                elif best_frame is None:
                    best_frame = annotated
                writer.write(annotated)
                if processed % PROGRESS_EVERY == 0:
                    pct = round(100.0 * index / total, 1) if total > 0 else None
                    best_txt = f"best score {top:.2f}" if top is not None else "no person detected"
                    common.emit(job_id, "progress",
                                message=f"Frame {index}/{total or '?'} · target in "
                                        f"{len(hits)} frame(s) · {best_txt}",
                                frame=index, total_frames=total or None, percent=pct,
                                target_frames=len(hits))
            else:
                annotated = frame.copy()
                vc.draw_detections(annotated, last_dets, threshold)
                writer.write(annotated)
            index += 1
    finally:
        cap.release()
    writer.close()

    if best_frame is None:
        return common.fail(job_id, "The video has no readable frames")

    vc.save_jpeg(os.path.join(out_dir, "preview.jpg"), best_frame)
    detections = {"vision_job": vision_job, "label": label, "video": video_path,
                  "fps": round(fps, 3), "frames": index, "processed_frames": processed,
                  "stride": stride, "threshold": threshold, "target_frames": len(hits),
                  "max_score": round(max(best_score, 0.0), 3), "hits": hits}
    vc.write_json(os.path.join(out_dir, "detections.json"), detections)
    common.emit(job_id, "result",
                message=f"'{label}' found in {len(hits)} of {processed} processed frame(s) · "
                        f"best score {max(best_score, 0.0):.2f}",
                target_frames=len(hits), processed_frames=processed,
                max_score=round(max(best_score, 0.0), 3))
    return 0


def main() -> int:
    job_dir_path = common.parse_job_dir_arg()
    job_id = common.job_id_from_dir(job_dir_path)
    cfg = common.read_config(job_id)
    common.mark_running(job_id, os.getpid())
    common.emit(job_id, "log", message="Vision run worker started")
    try:
        from .. import runtime as training_runtime
        training_runtime.ensure_job_requirements(
            job_dir_path, on_event=lambda msg: common.emit(job_id, "log", message=msg))
    except Exception as exc:
        return common.fail(job_id, f"Vision requirements install failed: {exc}")
    try:
        code = run(job_id, cfg)
    except Exception as exc:
        return common.fail(job_id, f"Vision run failed: {exc}")
    if code == 0:
        common.mark_done(job_id, os.path.join(job_dir_path, "out"))
    return code


if __name__ == "__main__":
    sys.exit(main())
