"""File I/O helpers — type detection, size limits, read/write utilities."""

import base64
import io
import logging
import os
from typing import Dict, Optional

logger = logging.getLogger("COOLEMS.Tools")


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# UNIT CONTRACT (2026-11-14, code-review B2): every constant in this block is a
# BYTE count, and every consumer here compares it against a byte length
# (os.path.getsize, len(content), len(await file.read())).
#
# NOTE the two copies of these names are NOT wired together: CLIENT/client_config/config.py
# declares FILE_MAX_*_BYTES as tunables (2 GB / 5 MB / 3 GB) but nothing imports them
# into this module - the literals below are what the UI/upload code actually enforces.
# If those config values are ever meant to apply, they must be read explicitly here;
# until then treat config.py's numbers as unused declarations, not live limits.
#
# The SERVER-side twin lives in tools/utils.py and uses the SAME names but a
# different unit for MAX_TEXT_CONTENT_SIZE (CHARS there, BYTES here) - see the
# block there for the full mapping. Do not "align" the numbers: the two limits
# guard different paths (agent tool payloads vs UI/HTTP upload bodies).
FILE_MAX_SIZE_BYTES = 100 * 1024 * 1024   # 100MB - max image/upload body size (bytes)
FILE_MAX_TEXT_CONTENT_BYTES = 500 * 1024  # 500KB - max text-file read size (bytes)
FILE_MAX_WRITE_BYTES = 10 * 1024 * 1024   # 10MB - max write/upload-to-folder body (bytes)

# Vision attachment budget (2026-09-10): attached images are downscaled to JPEG so
# their base64 payload stays under this cap. ~500KB of pixels ~= 670K chars base64,
# i.e. a few K vision tokens - small enough that several images per turn fit the
# context window while leaving room for the model's answer.
VISION_IMAGE_MAX_BYTES = 500 * 1024        # target max JPEG size after downscaling (~500 KB)
VISION_IMAGE_MAX_BASE64_CHARS = 700_000   # ~525KB raw -> trigger to compress

# Backward-compatible aliases (some code imports these names). All BYTES:
# MAX_FILE_SIZE  -> upload endpoints + image encode (len(content) / getsize)
# MAX_TEXT_CONTENT_SIZE -> read_text_file / read_docx_as_text (byte size check)
# MAX_WRITE_SIZE -> read_endpoints save path (len(data_bytes))
MAX_FILE_SIZE = FILE_MAX_SIZE_BYTES
MAX_TEXT_CONTENT_SIZE = FILE_MAX_TEXT_CONTENT_BYTES
MAX_WRITE_SIZE = FILE_MAX_WRITE_BYTES


TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".log",
    ".py", ".js", ".html", ".css", ".json", ".xml", ".yaml", ".yml", ".toml", ".ini", ".conf",
    ".csv", ".tsv", ".sh", ".bat", ".ps1", ".sql",
    ".cpp", ".c", ".h", ".hpp", ".java", ".kt", ".rs", ".go", ".rb", ".php", ".pl", ".r", ".m", ".swift", ".scala",
}

EXCLUDED_FOLDERS = {
    "__pycache__", "_old",
}

IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".gif", ".webp", ".bmp", ".dib",
    ".tif", ".tiff", ".ico", ".icns", ".svg", ".svgz", ".avif", ".apng",
    ".tga", ".ras", ".pcx", ".hdr", ".qoi",
}


# ---------------------------------------------------------------------------
# File type helpers
# ---------------------------------------------------------------------------


def is_text_file(filename: str) -> bool:
    """Return True when *filename* has a known text extension."""
    ext = os.path.splitext(filename.lower())[1]
    return ext in TEXT_EXTENSIONS


def is_image_file(filename: str) -> bool:
    """Return True when *filename* has a known image extension."""
    ext = os.path.splitext(filename.lower())[1]
    return ext in IMAGE_EXTENSIONS


def sniff_image_type(filepath: str, sniff_bytes: int = 24) -> Optional[str]:
    """Return the image format name when the file's magic bytes are a known image, else None.

    Header-based detection (not extension-based), so an image with a wrong or missing
    extension is still recognized and the UI can present it as a picture.
    """
    try:
        with open(filepath, "rb") as f:
            head = f.read(sniff_bytes)
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"BM"):
        return "bmp"
    if head[:4] == b"\x00\x00\x01\x00":
        return "ico"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if head[:4] == b"icns":
        return "icns"
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return "avif"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1"):
        return "heif"          # HEIF container
    if head[:2] == b"\x01\xda":
        return "sgi"           # SGI .rgb image
    if head[0] == 0x0A and head[1] in (0, 2, 3, 4, 5) and head[2] in (0, 1):
        return "pcx"
    if head.startswith(b"#?RADIANCE") or head.startswith(b"#?RGBE"):
        return "hdr"
    if head[:4] == b"qoif":
        return "qoi"
    if len(head) >= 18:
        # TGA: no magic bytes - image type (byte 2), color map spec (bytes 3-7),
        # bits per pixel (byte 16). Uncompressed/truecolor types carry no color map.
        image_type = head[2]
        bpp = head[16]
        if (image_type in (2, 3, 10, 11) and bpp in (15, 16, 24, 32)
                and head[3:7] == b"\x00\x00\x00\x00"
                and head[0] == 0 and head[1] == 0):
            return "tga"
    return None


def looks_binary(filepath: str, sniff_bytes: int = 8192) -> bool:
    """Return True when the file's content looks binary (a NUL byte in the head).

    Content-based check (not extension-based), so extensionless text files like
    ``.gitignore`` or ``LICENSE`` pass as text and any real binary is caught.
    A read failure counts as binary (safe default: the caller then refuses to edit).
    """
    try:
        with open(filepath, "rb") as f:
            return b"\x00" in f.read(sniff_bytes)
    except OSError:
        return True


# ---------------------------------------------------------------------------
# File I/O helpers
# ---------------------------------------------------------------------------


def _compress_image_to_jpeg_bytes(image_bytes: bytes, max_bytes: int = VISION_IMAGE_MAX_BYTES):
    """Compress an in-memory image to JPEG so its payload stays <= ~max_bytes.

    Strategy:
      1. Try the original size at decreasing quality steps until it fits.
      2. If even the lowest quality is too big, downscale (Lanczos) in 0.7x steps and retry -
         resolution costs more tokens than mild JPEG artifacts.

    Returns JPEG bytes, or None when Pillow is unavailable or the image cannot be decoded
    (the caller then encodes the original file). GIF/WebP/TIFF are flattened to their FIRST
    frame; alpha is composited onto white so screenshots keep readable text.
    """
    try:
        from PIL import Image, ImageOps  # lazy: Pillow is optional at runtime
    except ImportError:
        logger.warning("Pillow not installed - cannot downscale image (add 'pillow' to CLIENT requirements)")
        return None

    try:
        img = Image.open(io.BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img)          # respect camera orientation
        if img.mode in ("RGBA", "LA", "P"):         # flatten transparency onto white
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")

        scale = 1.0
        for _pass in range(8):                      # bounded: at most 8 downscale passes
            w, h = img.size
            if scale < 1.0:
                new_size = (max(64, int(w * scale)), max(64, int(h * scale)))
                img = img.resize(new_size, Image.LANCZOS)
            for quality in (85, 75, 65, 55, 45):
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=quality, optimize=True)
                data = buf.getvalue()
                if len(data) <= max_bytes:
                    return data
            scale *= 0.7                            # still too big -> downscale more
        return None                                 # gave up (should be practically impossible)
    except Exception as e:
        logger.error("Failed to compress image to JPEG: %s", e)
        return None


def encode_image_to_base64(filepath: str) -> Optional[str]:
    """Read an image file and return its base64 payload for vision processing.

    BIG-IMAGE when the raw file would produce a base64 string
    larger than VISION_IMAGE_MAX_BASE64_CHARS (~500KB of pixels), the image is
    re-encoded as a downscaled JPEG capped at ~VISION_IMAGE_MAX_BYTES. A 7MB PNG
    nearly filled the whole context window and starved the output (the clamp hit
    its 1024-token floor and every answer was cut off mid-sentence).

    Returns ``None`` when the file exceeds :data:`MAX_FILE_SIZE` or an error occurs.
    """
    try:
        file_size = os.path.getsize(filepath)
        if file_size > MAX_FILE_SIZE:
            logger.warning("Image too large: %s (%d bytes)", filepath, file_size)
            return None

        with open(filepath, "rb") as f:
            image_bytes = f.read()

        # base64 grows the payload by ~4/3; only compress when it would exceed the cap.
        if len(image_bytes) * 4 // 3 > VISION_IMAGE_MAX_BASE64_CHARS:
            logger.info(
                "Image %s is big (%d bytes raw, ~%d chars base64) - downscaling to JPEG <= %d KB",
                os.path.basename(filepath), file_size, len(image_bytes) * 4 // 3,
                VISION_IMAGE_MAX_BYTES // 1024,
            )
            compressed = _compress_image_to_jpeg_bytes(image_bytes)
            if compressed is not None:
                image_bytes = compressed

        b64_data = base64.b64encode(image_bytes).decode("utf-8")
        logger.info(
            "Encoded image %s: %d chars base64", os.path.basename(filepath), len(b64_data)
        )
        return b64_data
    except Exception as e:
        logger.error("Failed to encode image %s: %s", filepath, e)
        return None


def read_docx_as_text(filepath: str, max_size: int = MAX_TEXT_CONTENT_SIZE) -> str:
    """Extract readable text from a .docx (Office Open XML) file.

    A .docx is a ZIP archive; its visible text lives in word/document.xml - one <w:t> run per
    fragment and one <w:p> paragraph per line. This returns that plain text so the preview
    panel shows content instead of raw ZIP bytes (read-only: saving extracted text back would
    corrupt the document).

    Raises:
        Any exception (bad ZIP, missing document.xml, parse error) is re-raised so the caller
        turns it into an HTTP 500 with a clear message.
    """
    import zipfile
    from xml.etree import ElementTree as ET

    W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

    size = os.path.getsize(filepath)
    if size > max_size:
        return f"File too large ({size} bytes), truncated to {max_size}"

    with zipfile.ZipFile(filepath) as z:
        xml_data = z.read("word/document.xml")

    root = ET.fromstring(xml_data)
    lines = []
    for p in root.iter(W_NS + "p"):
        text = "".join(t.text or "" for t in p.iter(W_NS + "t"))
        lines.append(text)
    return "\n".join(lines)


def _sanitize_for_display(text: str) -> str:
    """Drop control characters that have no display meaning (keep \\n, \\r, \\t).

    Used ONLY for display/prompt consumers. Never apply it to content that can be
    saved back to disk - it would permanently strip legitimate control characters
    (form feeds, ESC, ...) from the file.
    """
    return "".join(c for c in text if ord(c) >= 32 or c in "\n\r\t")


def read_text_file(filepath: str, max_size: int = MAX_TEXT_CONTENT_SIZE,
                   sanitize: bool = False) -> str:
    """Read text file with encoding detection.

    Tries multiple encodings (UTF-8 first), then falls back to a binary decode with
    ``errors='ignore'`` when every named encoding fails.

    Args:
        sanitize: when True, control characters (except \\n, \\r, \\t) are removed for
            display/prompt use. Default False returns the content losslessly, so a
            read -> save round-trip (preview edit, compare view) never drops
            legitimate control characters from the file.

    Raises:
        Exception: any error raised while reading is re-raised.
    """
    try:
        size = os.path.getsize(filepath)
        if size > max_size:
            return f"File too large ({size} bytes), truncated to {max_size}"

        encodings = ["utf-8", "utf-16", "ascii", "latin-1", "cp1252"]
        for enc in encodings:
            try:
                with open(filepath, "r", encoding=enc) as f:
                    content = f.read(max_size)
                return _sanitize_for_display(content) if sanitize else content
            except (UnicodeDecodeError, UnicodeError):
                continue

        # Fallback: read as binary and decode with ignore
        with open(filepath, "rb") as f:
            content = f.read(max_size)
        decoded = content.decode("utf-8", errors="ignore")
        return _sanitize_for_display(decoded) if sanitize else decoded
    except Exception as e:
        logger.error("Failed to read file %s: %s", filepath, e)
        raise


def get_file_info(filepath: str, filename: str) -> Dict:
    """Get file metadata and optional content.

    Returns a dict with keys: ``path``, ``name``, ``is_text``, ``content``, ``size``.
    For text files the full content is included; for binary files only metadata.
    """
    info = {"path": filepath, "name": filename, "is_text": False, "content": None, "size": 0}
    try:
        info["size"] = os.path.getsize(filepath)
        if is_text_file(filename):
            info["is_text"] = True
            info["content"] = read_text_file(filepath)
    except Exception as e:
        logger.error("Failed to get file info %s: %s", filepath, e)
    return info
