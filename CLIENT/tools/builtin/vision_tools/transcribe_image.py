"""Transcribe image function - extracts text from images using OCR model

UPDATED
  - Auto-normalization (2026-11-09): non-standard/multi-frame images (MPO depth
    photos, multi-frame containers, exotic modes like CMYK/P, oversized scans) are
    converted to a clean single-frame PNG before being sent to the OCR backend,
    which otherwise hangs/timeouts on them. Plain JPEG/PNG/BMP/GIF/TIFF pass
    through untouched; conversion failures fall back to the original bytes.
  - Optional `image_base64` parameter: when the caller already has the raw pixels
    (e.g. an image just uploaded in this chat turn), they are used DIRECTLY -- no
    disk read needed at all.
  - Per-turn attachment bridge: if `filename` matches an image attached to the
    CURRENT chat turn, its in-memory base64 is used directly (the exact same bytes
    that ride on the user message for vision) instead of re-reading from disk.
  - Auto-save: when transcribing pixels that do not exist as a file yet (direct
    base64 with no saved name), the image is saved into .temp/images/ under a clear
    name and that name is reported in the result, so it can be referenced later
    (scratch policy: images never land in the working_root root).
"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "transcribe_image",
        "description": (
            "OCR text extraction only - use ONLY when the user explicitly asks to "
            "transcribe an image / extract its text; otherwise just use view_image.\n"
            "For looking at, describing or understanding an image (what is it, what do "
            "you see, does it look right) NEVER call this tool: view_image gives you the "
            "pixels. This one returns plain text only - no colours, layout or content.\n"
            "Accepts a file path or raw base64 pixels."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Image path inside working_root ('shot.png')."
                },
                "image_base64": {
                    "type": "string",
                    "description": "Raw base64 image bytes (no data-URL prefix); transcribed directly, unsaved pixels auto-saved to .temp/images/."
                }
            },
            "required": []
        }
    }
}

import logging

from config import OCR_TIMEOUT
import base64
from ..utils import find_file, is_image_file, SCRATCH_IMAGES_DIR, locate_scratch_image

logger = logging.getLogger("COOLEMS.Tools.Vision")


def _looks_like_base64(data: str) -> bool:
    """Cheap sanity check that a string is plausibly raw base64 image data."""
    if len(data) < 100:
        return False
    import re

    sample = data[:512]
    # '=' padding can only appear at the very end of the payload, so a prefix
    # check on the alphabet is safe for long payloads.
    return bool(re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", sample))


def _auto_save_name() -> str:
    """Build a unique auto-save filename for pixels that have no saved name yet.

    SCRATCH POLICY: the auto-save lands in
    <working_root>/.temp/images/, never in the working_root root.
    """
    import os
    from datetime import datetime
    from ..utils import SCRATCH_IMAGES_DIR

    root = get_working_root_safe()
    img_dir = os.path.normpath(os.path.join(root, SCRATCH_IMAGES_DIR))
    base_name = "transcribed_image_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".png"
    candidate = os.path.join(img_dir, base_name)
    counter = 1
    while os.path.exists(candidate):
        candidate = os.path.join(img_dir, f"{base_name[:-4]}_{counter}.png")
        counter += 1
    return os.path.basename(candidate)


def get_working_root_safe() -> str:
    """Working root with a friendly error instead of an uncaught RuntimeError."""
    from ..utils import get_working_root

    try:
        return get_working_root()
    except Exception as e:
        raise RuntimeError(str(e))


# Formats that plain, single-frame images ship in and need NO normalization.
_OCR_SAFE_FORMATS = {"JPEG", "PNG", "BMP", "GIF", "TIFF"}
# Longest-side cap for OCR input: keeps huge phone photos well inside what the
# OCR backend can chew without timing out, while staying far above any text size.
_OCR_MAX_SIDE_PX = 4096


def _normalize_for_ocr(image_base64: str) -> tuple[str, str]:
    """Normalize raw base64 image data into an OCR-friendly payload.

    Smartphone cameras sometimes emit MPO (multi-picture) containers even under a
    .jpeg/.jpg extension; these hang the OCR backend and cause hard timeouts. This
    helper detects such payloads and converts them to a clean single-frame PNG
    (RGB, metadata stripped, longest side capped). Plain safe formats pass through
    unchanged. On ANY problem the original bytes are returned untouched so the
    happy path is never broken by the safety net itself.

    Returns:
        Tuple of (possibly_converted_base64, human_readable_note_or_empty_string).
    """
    try:
        import io
        from PIL import Image, ImageOps

        raw = base64.b64decode(image_base64)
        img = Image.open(io.BytesIO(raw))
        fmt = (img.format or "").upper()

        needs_convert = False
        reason = ""
        if fmt not in _OCR_SAFE_FORMATS:
            needs_convert = True
            reason = f"non-standard format '{fmt}'"
        elif getattr(img, "n_frames", 1) > 1:
            needs_convert = True
            reason = f"multi-frame {fmt} container ({getattr(img, 'n_frames', '?')} frames)"
        elif img.mode not in ("RGB", "L"):
            needs_convert = True
            reason = f"exotic color mode '{img.mode}'"
        elif max(img.size) > _OCR_MAX_SIDE_PX:
            needs_convert = True
            reason = f"oversized dimensions {img.width}x{img.height}"

        if not needs_convert:
            return image_base64, ""

        # Flatten transparency/EXIF orientation onto white, then keep it simple RGB.
        img = ImageOps.exif_transpose(img)
        frame = img.convert("RGBA") if "A" in img.getbands() else img.convert("RGB")
        if max(frame.size) > _OCR_MAX_SIDE_PX:
            frame.thumbnail((_OCR_MAX_SIDE_PX, _OCR_MAX_SIDE_PX), Image.LANCZOS)
        buf = io.BytesIO()
        frame.save(buf, format="PNG")
        logger.info(f"[OCR] Normalized image for OCR ({reason}) -> single-frame PNG {frame.width}x{frame.height}")
        note = (f"[Image auto-normalized before OCR: {reason}; converted to a clean "
                f"single-frame PNG {frame.width}x{frame.height}px.]\n\n")
        return base64.b64encode(buf.getvalue()).decode("utf-8"), note
    except Exception as e:
        # Safety net must never break transcription of otherwise-fine images.
        logger.warning(f"[OCR] Normalization skipped (keeping original bytes): {e}")
        return image_base64, ""


def transcribe_image(filename: str = "", image_base64: str = "") -> str:
    """Transcribe/extract text from an image using OCR.
    Uses the active provider (Ollama or llama.cpp) from ProviderManager.
    Returns extracted text.

    Args:
        filename: Image file name. Can include relative folder path (e.g. 'screenshot.png' or 'images/screenshot.png').
                  File is searched for inside working_root using find_file().
        image_base64: Optional raw base64-encoded image bytes (no data-URL prefix).
                      When provided, these pixels are used directly -- no disk read.
    """
    import os

    filename = (filename or "").strip()
    image_base64 = (image_base64 or "").strip()

    if not filename and not image_base64:
        return "Error: Provide either 'filename' (an image inside working_root) or 'image_base64' (raw base64 pixels)."

    source_note = ""  # prefix added to the result explaining where the pixels came from

    try:
        if image_base64:
            # ---- DIRECT PIXELS PATH (2026-08-26): caller already has the bytes ----
            if not _looks_like_base64(image_base64):
                return "Error: 'image_base64' does not look like valid base64 data."

            if filename:
                # Pixels + a name: verify the file really exists so we can report it.
                try:
                    filepath = find_file(filename)
                except Exception as e:
                    return f"Error: Could not search for '{filename}': {e}"
                if not filepath:
                    # SCRATCH FALLBACK (2026-11-09): a bare image name usually lives in
                    # .temp/images or .temp/screenshots now, not at the working_root root.
                    filepath = locate_scratch_image(filename)
                if not filepath or not is_image_file(filepath):
                    return f"Error: Image file not found (direct pixels were provided for an unknown name): {filename}"

            else:
                # Pixels without a saved name -> auto-save so the image has a name later.
                try:
                    root = get_working_root_safe()
                except Exception as e:
                    return f"Error: Cannot determine working_root to save the image: {e}"
                saved_filename = _auto_save_name()
                # SCRATCH POLICY (2026-11-09): auto-saved OCR images go to .temp/images/.
                img_dir = os.path.normpath(os.path.join(root, SCRATCH_IMAGES_DIR))
                os.makedirs(img_dir, exist_ok=True)
                target_path = os.path.join(img_dir, saved_filename)
                with open(target_path, "wb") as f:
                    f.write(base64.b64decode(image_base64))
                source_note = (f"[Image auto-saved to '{SCRATCH_IMAGES_DIR}/{saved_filename}' - use this exact name to refer to it later.]\n\n")
                logger.info(f"[OCR] Auto-saved direct-base64 image as {target_path}")

        else:
            # ---- FILE PATH: resolve the image inside working_root ----
            try:
                filepath = find_file(filename)
            except Exception as e:
                return f"Error: Could not search for '{filename}': {e}"

            if not filepath:
                # SCRATCH FALLBACK (2026-11-09): a bare image name usually lives in
                # .temp/images or .temp/screenshots now, not at the working_root root.
                filepath = locate_scratch_image(filename)

            if not filepath:
                # (2026-08-26 per-turn bridge): the file may be an image attached to
                # THIS chat turn -- its pixels are already in memory, use them directly.
                try:
                    from ..utils import get_current_turn_attachments
                    attachments = get_current_turn_attachments()
                    key = filename.split("/")[-1]
                    if key in attachments:
                        logger.info(f"[OCR] Using in-memory pixels of turn-attached image: {key}")
                        source_note = (f"[Used the base64 pixels attached to this message directly "
                                       f"(saved file: {key}).]\n\n")
                        image_base64 = attachments[key]
                    else:
                        return f"Error: Image file not found: {filename}"
                except Exception as e:
                    logger.debug(f"[OCR] Turn-attachment lookup unavailable ({e}) - falling back to disk-only error")
                    return f"Error: Image file not found: {filename}"

            if not image_base64:
                # Normal case: read the bytes from disk.
                if not is_image_file(filepath):
                    return f"Error: File is not an image: {filename}"
                try:
                    with open(filepath, 'rb') as f:
                        image_base64 = base64.b64encode(f.read()).decode('utf-8')
                except Exception as e:
                    return f"Error: Could not read image file: {str(e)}"

        # ---- AUTO-NORMALIZATION (2026-11-09): make pixels OCR-safe ----
        # MPO/multi-frame/exotic/oversized inputs are converted to a clean
        # single-frame PNG here, transparently, before hitting the provider.
        image_base64, normalize_note = _normalize_for_ocr(image_base64)
        if normalize_note:
            source_note += normalize_note

        # ---- Run OCR through the active provider (SERVER-side delegation) ----
        try:
            from app.provider_manager import ProviderManager
        except ImportError:
            return "Error: ProviderManager not available. Provider not initialized."

        provider = ProviderManager.get_provider()
        if provider is None:
            return "Error: No active provider configured."

        ocr_models = ProviderManager.get_ocr_models()
        if not ocr_models:
            return "Error: No OCR models configured."

        logger.info(f"[OCR] Transcribing image ({'direct/turn pixels' if source_note else 'from file'}): {filename or '<direct pixels>'}")

        # Call provider's async OCR method.
        # (2026-09 threadless refactor): the second executor layer is GONE. In production this tool
        # body runs inside asyncio.to_thread() from RemoteToolOrchestrator.execute_tool - i.e. in a
        # worker thread with NO running event loop - so ONE plain asyncio.run() around the await is
        # the honest bridge (no ThreadPoolExecutor wrapping it). The OCR_TIMEOUT budget is enforced
        # INSIDE that loop via wait_for, so a hung SERVER-side transcription is cancelled cleanly
        # instead of leaking a blocked worker thread forever.
        import asyncio

        async def _do_ocr():
            return await provider.ocr_transcribe(image_base64, ocr_models)

        try:
            result = asyncio.run(asyncio.wait_for(_do_ocr(), timeout=OCR_TIMEOUT))
        except (asyncio.TimeoutError, TimeoutError):
            logger.error(f"[OCR] OCR timed out after {OCR_TIMEOUT}s")
            return f"Error: OCR transcription timed out after {OCR_TIMEOUT} seconds."
        except Exception as e2:
            logger.error(f"[OCR] Async execution failed: {e2}")
            return f"Error: OCR execution failed: {str(e2)}"

        if isinstance(result, str) and result.startswith("ERROR"):
            # Surface the provider error cleanly (keep it for the model to react to).
            return source_note + result if source_note else result
        return source_note + (result or "")

    except Exception as e:
        logger.error(f"[OCR] Transcription failed: {e}", exc_info=True)
        return f"Error: OCR transcription failed: {str(e)}"