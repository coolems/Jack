"""Read file content from working_root directory with secure path resolution.

read_file returns content ONLY for UTF-8 text files, delivered in chunks of
READ_FILE_PART_CHARS (20K) characters: a file under one chunk comes back whole with
'chunk 1/1 - there is only 1 part' in the header; a bigger file returns chunk 1 and
the header reports 'chunk 1/N - there are N parts' so the AI knows exactly how much
is left. part=N reads any specific chunk.

Every result starts with ONE header line reporting the file's TYPE, size and encoding.
A non-UTF-8 file never errors and never dumps bytes: the tool reports the file's size,
encoding and type and points the AI to python_exec to read it however it needs.
There is no size guard and no user dialog anywhere in this tool.
"""

import mimetypes
import os

from tools.utils import (get_working_root, resolve_path_to_dir, validate_filename,
                         guard_path_inside_working_root, locate_scratch_file)

import logging
logger = logging.getLogger(__name__)


# Chunk size (CHARS) for UTF-8 text reads. A file that fits in one chunk is returned
# whole; a bigger one is paged with part=N.
READ_FILE_PART_CHARS: int = 20_000


__tool_description__ = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": (
            "Read a file's content - any file kind, no size guard. Every result starts "
            "with a header reporting the file's type, size and encoding. Content is "
            "returned only for UTF-8 text files, in chunks of 20000 chars: small files "
            "come back whole (chunk 1/1), bigger files return chunk 1 of N and the "
            "header says how many parts exist - page with part=N. A non-UTF-8 file "
            "never errors: the result reports its size, encoding and type and tells "
            "you to use python_exec to read it as you need. For images use view_image "
            "(transcribe_image only when the user explicitly asks for OCR text) "
            "over reading bytes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Bare file name, no slashes ('config.py')."
                },
                "path": {
                    "type": "string",
                    "description": ("Directory ONLY, relative to working_root ('' = "
                                    "working_root). The folder goes here, never inside "
                                    "filename ('static/ui/css' + 'app.css')."),
                    "default": ""
                },
                "part": {
                    "type": "integer",
                    "description": (
                        "Which chunk to read (1-based). 0/omitted = chunk 1. Each chunk "
                        "is 20000 chars; the header reports 'chunk P/T - there are T "
                        "parts' so you know what remains."
                    ),
                    "default": 0
                }
            },
            "required": ["filename"]
        }
    }
}


# Magic-byte signatures -> human-readable file kind (most specific first).
_MAGIC_KINDS = (
    (b"SQLite format 3\x00", "SQLite database"),
    (b"\x89PNG\r\n\x1a\n", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"GIF87a", "GIF image"),
    (b"GIF89a", "GIF image"),
    (b"%PDF", "PDF document"),
    (b"PK\x03\x04", "ZIP archive (zip/jar/docx/xlsx/apk)"),
    (b"\x1f\x8b", "gzip archive"),
    (b"BZh", "bzip2 archive"),
    (b"\xfd7zXZ\x00", "xz archive"),
    (b"7z\xbc\xaf\x27\x1c", "7-Zip archive"),
    (b"Rar!\x1a\x07", "RAR archive"),
    (b"ID3", "MP3 audio"),
    (b"\x00\x00\x01\x00", "Windows icon (ICO)"),
    (b"OggS", "Ogg audio/video"),
    (b"fLaC", "FLAC audio"),
    (b"\x7fELF", "ELF binary (Linux)"),
    (b"MZ", "Windows executable (PE)"),
    (b"\x00\x61\x73\x6d", "WebAssembly module"),
    (b"BM", "BMP image"),
)

# Extension fallback for the kind label when magic bytes say nothing.
_EXT_KIND = {
    ".py": "Python source", ".js": "JavaScript source", ".ts": "TypeScript source",
    ".html": "HTML document", ".htm": "HTML document", ".css": "CSS stylesheet",
    ".json": "JSON data", ".md": "Markdown document", ".xml": "XML document",
    ".yaml": "YAML data", ".yml": "YAML data", ".toml": "TOML data",
    ".csv": "CSV table", ".sql": "SQL script", ".log": "log file",
    ".db": "database file", ".sqlite": "SQLite database", ".sqlite3": "SQLite database",
    ".png": "PNG image", ".jpg": "JPEG image", ".jpeg": "JPEG image", ".gif": "GIF image",
    ".webp": "WebP image", ".bmp": "BMP image", ".svg": "SVG vector image",
    ".zip": "ZIP archive", ".gz": "gzip archive", ".pdf": "PDF document",
    ".exe": "Windows executable (PE)", ".dll": "Windows library (PE)",
}


def _human_size(nbytes: int) -> str:
    """Compact human size for the header line ('52.3 MB', '4875 B')."""
    if nbytes < 1024:
        return f"{nbytes} B"
    if nbytes < 1024 * 1024:
        return f"{nbytes / 1024:.1f} KB"
    if nbytes < 1024 * 1024 * 1024:
        return f"{nbytes / (1024 * 1024):.1f} MB"
    return f"{nbytes / (1024 * 1024 * 1024):.2f} GB"


def _describe_kind(filepath: str, data: bytes) -> str:
    """Human-readable file kind: magic bytes first, then extension, then mimetypes."""
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WebP image"
    for sig, label in _MAGIC_KINDS:
        if data.startswith(sig):
            return label
    ext = os.path.splitext(filepath)[1].lower()
    if ext in _EXT_KIND:
        return _EXT_KIND[ext]
    mime, _enc = mimetypes.guess_type(filepath)
    return mime if mime else "unknown"


def _decode_utf8(data: bytes):
    """(text, encoding_label) when the bytes are UTF-8 text, else (None, None)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8 (BOM)"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return None, None


def _non_utf8_label(data: bytes) -> str:
    """Best name for the encoding of a file that is not UTF-8 text."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if b"\x00" in data[:8192]:
        return "binary"
    return "non-UTF-8 text"


def _header(filename: str, kind: str, nbytes: int, enc: str, extra: str = "") -> str:
    """The one-line report every read starts with (type / size / encoding)."""
    return (f"[read_file {filename} | type: {kind} | size: {_human_size(nbytes)}"
            f" | encoding: {enc}{extra}]")


def read_file(filename: str, path: str = "", part: int = 0) -> str:
    """Read a file's content from the working_root directory.

        SECURITY RULE - CRITICAL:
            * filename = JUST THE FILE NAME only (e.g. 'config.py'). NO slashes allowed!
            * path = DIRECTORY ONLY where the file lives (e.g. 'local_ai/config')
            * To read 'local_ai/CLIENT/client_config/config.py':  filename='config.py', path='local_ai/CLIENT/client_config'

        Args:
            filename: Just the file name (no path). Example: 'myfile.txt'. NEVER include '/' or '\\'.
            path: Directory path only (no filename). Relative paths resolve against working_root ONLY.
                  Empty string reads from working_root. Use dot or root for working_root.
            part: Which 20K-char chunk to read (1-based). 0/omitted = chunk 1.

        Returns:
            A header line (file type / size / encoding / chunk P of T) + the chunk, or an
            error message on failure. A non-UTF-8 file never fails: the result reports the
            file's size, encoding and type and points to python_exec to read it as needed.
    """
    try:
        # GUARD 1 — validate filename contains no traversal / separators
        validate_filename(filename, label="Filename")

        effective_working = get_working_root()
        dirpath = resolve_path_to_dir(effective_working, path)

        filepath = os.path.normpath(os.path.join(dirpath, filename))

        # GUARD 2 — final check: resolved absolute path must stay inside working_root
        guard_path_inside_working_root(filepath, effective_working, label="Resolved file path")

        if not os.path.isfile(filepath):
            # SCRATCH FALLBACK (2026-11-09): write_file redirects a bare plan/scratch name
            # out of the working_root top level, so a bare read of that name must find it
            # in its .temp home (.temp/plans/ for plans, .temp/ for scratch).
            scratch = locate_scratch_file(filename, effective_working)
            if scratch:
                filepath = scratch
            else:
                return f"Error: File not found: {filepath}"

        # BYTE-EXACT read (2026-09-22 fix): text mode converts CRLF -> \n. Decode once at
        # the edge; a failed UTF-8 decode is a FILE KIND, not an error (2026-12-01).
        with open(filepath, 'rb') as f:
            data = f.read()

        kind = _describe_kind(filepath, data)
        try:
            part = int(part or 0)
        except (TypeError, ValueError):
            part = 0
        if part < 0:
            part = 0

        text, enc = _decode_utf8(data)

        if text is None:
            # NOT UTF-8: never an error, never a byte dump. Report what the file IS and
            # hand the AI the right tool for reading it any way it needs.
            enc = _non_utf8_label(data)
            logger.info(f"[read_file] Non-UTF-8 file '{filename}' from '{dirpath}' "
                        f"({len(data)} bytes, {enc}, kind={kind})")
            hint = (" For images use view_image (transcribe_image only if the user "
                    "explicitly asks for OCR text) instead."
                    if "image" in kind else "")
            return _header(filename, kind, len(data), enc) + (
                f"\nThis file is {_human_size(len(data))}, encoding: {enc}, type: {kind}. "
                "read_file returns content only for UTF-8 text files. Use the python_exec "
                "tool to read it as you need (open it in binary mode, or with a matching "
                f"library such as sqlite3, zipfile or PIL).{hint}"
            )

        total_chars = len(text)
        total_parts = max(1, -(-total_chars // READ_FILE_PART_CHARS))
        if part == 0:
            part = 1
        logger.info(f"[read_file] Read '{filename}' from '{dirpath}' "
                    f"(chunk {part}/{total_parts} of {total_chars} chars, {enc}, kind={kind})")
        if part > total_parts:
            # 'Error:' FIRST so the loop's error detection (result_is_error reads
            # the head) marks this call failed like every other tool error.
            return (f"Error: part {part} does not exist - '{filename}' has {total_parts} "
                    f"part(s) of {READ_FILE_PART_CHARS} chars ({total_chars} chars total). "
                    f"Use part=1..{total_parts}.")
        start = (part - 1) * READ_FILE_PART_CHARS
        chunk = text[start:start + READ_FILE_PART_CHARS]
        parts_note = (" - there is only 1 part" if total_parts == 1
                      else f" - there are {total_parts} parts")
        return _header(filename, kind, len(data), enc,
                       extra=f" | chunk {part}/{total_parts}{parts_note}") + "\n" + chunk

    except ValueError as e:
        # Path validation errors are security violations — log and reject
        logger.warning(f"[read_file] Security violation for filename='{filename}', path='{path}': {e}")
        return f"Error: {e}"
    except Exception as e:
        logger.error(f"[read_file] Error reading '{filename}' in '{path}': {e}")
        return f"Error reading file: {e}"
